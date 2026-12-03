"""Publish a MusicXML score with the timing and audio of a paired MIDI performance."""

import argparse
from collections import defaultdict
from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET
from zipfile import ZipFile

import cairosvg
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.transformPen import TransformPen
from fontTools.svgLib.path import parse_path
import verovio

import flight
import midi
from score import Chord
import settings


SVG = '{http://www.w3.org/2000/svg}'
MEI = 'http://www.music-encoding.org/ns/mei'
HREF = '{http://www.w3.org/1999/xlink}href'
NUMBER = r'-?\d+(?:\.\d+)?'
POSITION = re.compile(rf'translate\(({NUMBER})[, ]+({NUMBER})\)')
SCALE = re.compile(rf'scale\(({NUMBER})(?:[, ]+{NUMBER})?\)')
STAFF_LINE = re.compile(rf'M\s*{NUMBER}[ ,]+({NUMBER})\s*L')


@dataclass(frozen=True)
class Attack:
    beat: float
    pitch: int
    staff: str
    head: tuple[float, float]


def score_layout(path, *, allow_hidden=False, recover_timing=False):
    toolkit = verovio.toolkit()
    toolkit.setOptions({
        'breaks': 'none', 'adjustPageWidth': True, 'adjustPageHeight': True,
        'svgViewBox': True, 'svgAdditionalAttribute': ['staff@n'],
        'xmlIdChecksum': True, 'header': 'none', 'footer': 'none',
    })
    if path.suffix.lower() == '.mxl':
        with ZipFile(path) as archive:
            container = ET.fromstring(archive.read('META-INF/container.xml'))
            rootfile = next(node for node in container.iter() if node.tag.split('}')[-1] == 'rootfile')
            loaded = toolkit.loadData(archive.read(rootfile.attrib['full-path']).decode('utf-8-sig'))
    else:
        loaded = toolkit.loadFile(str(path))
    if not loaded or toolkit.getPageCount() != 1:
        raise ValueError('Could not engrave MusicXML as one continuous system')
    svg = toolkit.renderToSVG(1)
    root = ET.fromstring(svg)
    drawing = root.find(f'{SVG}svg')
    _, _, width, height = map(float, drawing.attrib['viewBox'].split())
    margin = drawing.find(f"{SVG}g[@class='page-margin']")
    left, top = map(float, POSITION.search(margin.attrib['transform']).groups())

    staves = {}
    staff_numbers = {}
    for staff in margin.iter(f'{SVG}g'):
        if staff.get('class') != 'staff':
            continue
        number = staff.attrib['data-n']
        lines = [float(match[1]) for node in staff.findall(f'{SVG}path')
                 if (match := STAFF_LINE.match(node.attrib['d']))]
        if len(lines) == 5 and number not in staves:
            staves[number] = sorted(lines)
        for note in staff.iter(f'{SVG}g'):
            if 'note' in note.get('class', '').split():
                staff_numbers[note.attrib['id']] = number
    if not staves or (len(staves) != 2 and not allow_hidden):
        raise ValueError('Expected a piano score with five-line staves')
    upper, *_, lower = sorted(staves.values()) if len(staves) > 1 else [*staves.values()] * 2
    unit = (upper[-1] - upper[0]) / 4
    staff_mid = -(top + (upper[0] + lower[-1]) / 2) / unit

    glyph_centres = {}
    for glyph in root.find(f'{SVG}defs').findall(f'{SVG}g'):
        pen = BoundsPen(None)
        for path_element in glyph.findall(f'{SVG}path'):
            parse_path(path_element.attrib['d'], TransformPen(pen, (1, 0, 0, -1, 0, 0)))
        if pen.bounds:
            x0, y0, x1, y1 = pen.bounds
            glyph_centres[glyph.attrib['id']] = ((x0 + x1) / 2, (y0 + y1) / 2)

    heads = {}
    for note in margin.iter(f'{SVG}g'):
        note_id = note.get('id')
        if note_id not in staff_numbers:
            continue
        head = note.find(f"{SVG}g[@class='notehead']/{SVG}use")
        if head is None:
            continue
        transform = head.attrib['transform']
        x, y = map(float, POSITION.search(transform).groups())
        scale = float(SCALE.search(transform)[1])
        dx, dy = glyph_centres[head.attrib[HREF][1:]]
        heads[note_id] = ((left + x + scale * dx) / unit, -(top + y + scale * dy) / unit)

    if recover_timing:
        # Use a separate playback document if the native MIDI exporter crashes on octave spans.
        # The engraving above retains the original span markings and element IDs.
        playback = ET.fromstring(toolkit.getMEI())
        ET.register_namespace('', MEI)
        for parent in playback.iter():
            for octave in parent.findall(f'{{{MEI}}}octave'):
                parent.remove(octave)
        if not toolkit.loadData(ET.tostring(playback, encoding='unicode')):
            raise ValueError('Could not load the MusicXML timing fallback')

    toolkit.renderToMIDI()  # Populates the pitch of each performed attack.
    attacks = []
    for event in toolkit.renderToTimemap():
        for played_id in event.get('on', []):
            note_id = toolkit.getNotatedIdForElement(played_id) or played_id
            values = toolkit.getMIDIValuesForElement(played_id)
            if note_id not in heads or 'pitch' not in values:
                if allow_hidden:
                    continue
                raise ValueError(f'Missing a printed head or MIDI pitch for MusicXML note {note_id}')
            attacks.append(Attack(event['qstamp'], values['pitch'], staff_numbers[note_id], heads[note_id]))

    # Outline text and flatten Verovio's nested SVG viewport into Melody's staff-space coordinates.
    width, height = width / unit, height / unit
    geometry = cairosvg.svg2svg(bytestring=svg.encode(), output_width=width, output_height=height)
    return geometry, width, height, staff_mid, sorted(attacks, key=lambda note: (note.beat, -note.pitch))


def align_performance(attacks, score_notes, performance_notes):
    if not attacks or [note.pitch for note in attacks] != [note.pitch for note in score_notes]:
        raise ValueError('MusicXML and score MIDI must have the same ordered pitches and attack count')
    # Expressive timing can reverse the attack order of different pitches within a chord.
    performed_by_pitch = defaultdict(list)
    for note in performance_notes:
        performed_by_pitch[note.pitch].append(note)
    performed = {pitch: iter(notes) for pitch, notes in performed_by_pitch.items()}
    empty = iter(())
    aligned = [next(performed.get(note.pitch, empty), None) for note in score_notes]
    if None in aligned or len(score_notes) != len(performance_notes):
        raise ValueError('Score and performance MIDI must have a one-to-one match for each pitch')
    return aligned


def prepare_data(attacks, performance, width, height, staff_mid, *, end=None):
    grouped = defaultdict(lambda: defaultdict(list))
    for index, note in enumerate(attacks):
        grouped[note.staff][note.beat].append(index)
    staves = [[Chord(beat, 0, [], notes) for beat, notes in chords.items()]
              for chords in grouped.values()]
    performed_song = midi.Song(performance, 0, None, None)
    heads = {i: note.head for i, note in enumerate(attacks)}
    flights = flight.flights(performed_song, staves, heads)
    s = settings
    end = max(note.end for note in performance) if end is None else end
    times = [i / s.FPS - s.LEAD for i in range(1 + math.ceil((s.LEAD + end + s.TAIL) * s.FPS))]
    centre, back = flight.framing(flights, times, s.SHOT, s.SHOT_MIDDLE, s.MARGIN, s.LINGER,
                                  s.SMOOTH * s.FPS, s.CAMERA, s.VIEW, staff_mid)
    return {
        'page': {'width': width, 'height': height, 'box': width},
        'end': end,
        'camera': {'centre': [round(x, 6) for x in centre], 'back': [round(x, 6) for x in back]},
        'settings': {'fps': s.FPS, 'lead': s.LEAD, 'staffMid': staff_mid, 'camera': s.CAMERA,
                     'lamp': s.LAMP, 'arc': flight.ARC, 'maxArc': flight.MAX_ARC},
        'flights': [[f.note, f.launch, f.land, *f.origin, *f.target] for f in flights],
        'notes': [[n.pitch, n.velocity, round(n.end - n.start, 4)] for n in performance],
        'held': [],
        'ties': [],
    }


def publish(args):
    if not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', args.song):
        raise ValueError('Song name must contain lowercase letters, digits, and hyphens')
    output = args.library / args.song
    if output.exists():
        raise ValueError(f'{output} already exists')
    score_notes = midi.read(args.score_midi)
    performance = midi.read(args.performance_midi)
    svg, width, height, staff_mid, attacks = score_layout(args.musicxml)
    aligned = align_performance(attacks, score_notes, performance)
    data = prepare_data(attacks, aligned, width, height, staff_mid)

    args.library.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=args.library, prefix='.musicxml-') as tmp:
        temporary = Path(tmp)
        song = temporary / 'song'
        song.mkdir()
        audio = args.audio
        if audio is None:
            audio = temporary / 'audio.wav'
            subprocess.run(['fluidsynth', '-ni', '-F', str(audio), '-r', '44100',
                            str(args.soundfont), str(args.performance_midi)], check=True)
        subprocess.run(['ffmpeg', '-nostdin', '-loglevel', 'error', '-i', str(audio), '-c:a', 'flac',
                        str(song / 'audio.flac')], check=True)
        (song / 'score.svg').write_bytes(svg)
        (song / 'song.json').write_text(json.dumps(data, separators=(',', ':')), encoding='utf-8')
        song.rename(output)
        names = sorted(path.name for path in args.library.iterdir() if path.is_dir()
                       and not path.name.startswith('.') and (path / 'song.json').is_file())
        index = temporary / 'index.json'
        index.write_text(json.dumps(names), encoding='utf-8')
        index.replace(args.library / 'index.json')
    print(f'{output}: {len(aligned)} matched notes')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('song', help='slug, such as bach-prelude-in-c-musicxml')
    parser.add_argument('musicxml', type=Path)
    parser.add_argument('score_midi', type=Path)
    parser.add_argument('performance_midi', type=Path)
    parser.add_argument('--library', type=Path, default=Path(__file__).resolve().parents[2] / 'static' / 'songs')
    audio = parser.add_mutually_exclusive_group(required=True)
    audio.add_argument('--audio', type=Path, help='audio rendered from the performance MIDI, starting at MIDI time zero')
    audio.add_argument('--soundfont', type=Path, help='SoundFont for rendering the performance MIDI using FluidSynth')
    try:
        publish(parser.parse_args())
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f'{error}\n')

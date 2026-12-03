"""Build the ASAP23 and PC50 comparison library from the INSPIRE test artifacts."""

import argparse
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
from html import unescape
import json
from pathlib import Path
import re
from signal import SIGSEGV
import subprocess
import sys
from tempfile import TemporaryDirectory

import numpy as np
from numba import njit

import midi
from prepare_musicxml import prepare_data, score_layout


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def rows(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        yield from csv.DictReader(stream)


def manifest(path, key):
    return {entry[key]: entry for entry in read_json(path)['items']}


def work_sources(project):
    inspire = project / 'INSPIRE2'
    exp = inspire / 'results/exp1128'
    pc = exp / 'pc50_asap_disjoint'
    pt = project / 'results/pt_rendering_public_recipe_20261124'
    official = pt / 'official_split_measure'
    asap_data = pt / 'asap-dataset-master'
    pc_data = project / 'backup/PianoCoRe'
    score_span = exp / 'score_span600/runs/dlm_feedback256/evaluation'
    asap_inspire = manifest(score_span / 'sampled.json', 'work')
    pc_inspire = manifest(pc / 'gru/prediction_manifest.json', 'work')
    asap_pt = manifest(official / 'rendering_reproduced/prediction_manifest.json', 'score_source')
    pc_pt = {}
    for path in sorted(pc.glob('pt2_*/prediction_manifest.json')):
        pc_pt.update(manifest(path, 'score_source'))

    asap_metadata = {}
    for row in rows(asap_data / 'metadata.csv'):
        if row['midi_score'] in asap_inspire and row['xml_score']:
            asap_metadata[row['midi_score']] = row
    refs = defaultdict(list)
    for row in read_json(official / 'reference_manifest.json'):
        refs[row['score']].append(row)

    pc_rows = list(rows(inspire / 'docs/PC50.csv'))
    pc_ids = {}
    for index, row in enumerate(pc_rows, 1):
        cache = pc / 'references' / f'{index}.npz'
        with np.load(cache) as data:
            if str(data['work']) != row['score_path']:
                raise ValueError(f'PC50 reference cache differs for {index}')
            pc_ids[row['score_path']] = set(data['ids'].tolist())
    pc_humans = {}
    pc_xml = {}
    for row in rows(pc_data / 'metadata.csv'):
        work = row['refined_score_midi_path']
        if work not in pc_ids:
            continue
        if row['score_xml_path']:
            pc_xml[work] = row['score_xml_path']
        if row['id'] in pc_ids[work]:
            rank = (row['is_transcription'].lower() in ('true', '1'),
                    int(float(row['refined_performance_interpolated_note_count'] or 0)), row['id'])
            if work not in pc_humans or rank < pc_humans[work][0]:
                pc_humans[work] = (rank, row)

    listening = (exp / 'listening/index.html').read_text(encoding='utf-8')
    titles = list(map(unescape, re.findall(r'<summary>([^<]+)</summary>', listening)))
    if len(titles) != len(asap_inspire) + len(pc_rows):
        raise ValueError('The listening page and test manifests differ in size')

    jobs = []
    for index, work in enumerate(sorted(asap_inspire), 1):
        row = asap_metadata[work]
        human = max(refs[work], key=lambda ref: ref['retained_notes'])
        title = titles[index - 1]
        jobs.append(dict(
            id=f'asap23-{index:02d}', corpus='ASAP23', title=title,
            xml=asap_data / row['xml_score'], score=asap_data / work,
            human=asap_data / human['performance'], alignment=Path(human['path']),
            inspire=Path(asap_inspire[work]['draws'][0]['midi']),
            coordinates=Path(asap_inspire[work]['draws'][0]['notes']),
            pt2=Path(asap_pt[work]['prediction_paths'][0]),
        ))
    for index, row in enumerate(pc_rows, 1):
        work = row['score_path']
        _, human = pc_humans[work]
        title = titles[len(asap_inspire) + index - 1]
        if index == 1:
            title = '肖邦《幻想即兴曲》 · Chopin — Fantaisie-Impromptu, Op. 66'
        jobs.append(dict(
            id=f'pc50-{index:02d}', corpus='PC50', title=title,
            xml=pc_data / 'raw' / pc_xml[work], score=pc_data / 'refined' / work,
            human=pc_data / 'refined' / human['refined_performance_midi_path'],
            alignment=pc_data / 'refined' / human['refined_alignment_path'],
            inspire=Path(pc_inspire[work]['draws'][0]['midi']),
            coordinates=Path(pc_inspire[work]['draws'][0]['notes']),
            pt2=Path(pc_pt[work]['prediction_paths'][0]),
        ))
    return jobs


@njit(cache=True)
def match_pitches(left, right, left_time, right_time, time_weight):
    """Maximum ordered same-pitch matches, preferring similar relative times."""
    n, m = len(left), len(right)
    trace = np.zeros((n + 1, m + 1), dtype=np.uint8)
    last = np.zeros(m + 1)
    current = np.zeros(m + 1)
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            best, direction = last[j], 1
            if current[j - 1] > best:
                best, direction = current[j - 1], 2
            if left[i - 1] == right[j - 1]:
                candidate = last[j - 1] + 1 - time_weight * abs(left_time[i - 1] - right_time[j - 1])
                if candidate >= best:
                    best, direction = candidate, 3
            current[j], trace[i, j] = best, direction
        last, current = current, last
    result = np.full(n, -1, dtype=np.int64)
    while n and m:
        direction = trace[n, m]
        if direction == 3:
            result[n - 1] = m - 1
            n -= 1
            m -= 1
        elif direction == 1:
            n -= 1
        else:
            m -= 1
    return result


def progress(times):
    times = np.asarray(times, dtype=float)
    return (times - times.min()) / max(times.max() - times.min(), 1e-9)


def pair_attacks(score, attacks):
    score_pitches = np.array([note.pitch for note in score])
    xml_pitches = np.array([note.pitch for note in attacks])
    if np.array_equal(score_pitches, xml_pitches):
        return np.arange(len(score))
    mapping = match_pitches(score_pitches, xml_pitches, progress([note.tick for note in score]),
                            progress([note.beat for note in attacks]), .8)
    recover_local_attacks(score, attacks, mapping)
    return mapping


def recover_local_attacks(score, attacks, mapping):
    """Recover reordered chord members using the surrounding score's timing."""
    anchor_beats = defaultdict(list)
    used = set()
    for note, index in zip(score, mapping, strict=True):
        if index >= 0:
            anchor_beats[note.tick].append(attacks[index].beat)
            used.add(index)
    if len(anchor_beats) < 2:
        return
    ticks = sorted(anchor_beats)
    beats = [float(np.median(anchor_beats[tick])) for tick in ticks]
    available = defaultdict(list)
    for index, attack in enumerate(attacks):
        if index not in used:
            available[attack.pitch].append((attack.beat, index))

    # Limit the search to a sixteenth note around the interpolated position. In particular,
    # don't light a different pitch or reuse an already matched attack when editions differ.
    tolerance = 0.25
    candidates = []
    unmatched = np.flatnonzero(mapping < 0)
    expected_beats = np.interp([score[i].tick for i in unmatched], ticks, beats)
    for i, expected in zip(unmatched, expected_beats, strict=True):
        if not ticks[0] <= score[i].tick <= ticks[-1]:
            continue
        choices = available[score[i].pitch]
        first = bisect_left(choices, (expected - tolerance, -1))
        last = bisect_right(choices, (expected + tolerance, len(attacks)))
        for beat, index in choices[first:last]:
            candidates.append((abs(beat - expected), i, index))

    for _, i, index in sorted(candidates):
        if mapping[i] < 0 and index not in used:
            mapping[i] = index
            used.add(index)


def read_notes(path):
    # Keep the renderer's note ordering and retain zero-length or dangling note-ons for animation.
    import mido

    source = mido.MidiFile(path)
    opened = defaultdict(deque)
    pending = []
    clock, tempo = 0., 500000
    tick = 0
    for event in mido.merge_tracks(source.tracks):
        tick += event.time
        clock += mido.tick2second(event.time, source.ticks_per_beat, tempo)
        if event.type == 'set_tempo':
            tempo = event.tempo
        elif event.type in ('note_on', 'note_off') and event.channel != 9:
            key = event.channel, event.note
            if event.type == 'note_on' and event.velocity:
                opened[key].append(len(pending))
                pending.append(midi.Note(clock, clock, event.note, event.velocity, tick))
            elif opened[key]:
                index = opened[key].popleft()
                note = pending[index]
                pending[index] = note._replace(end=clock, ticks=tick - note.tick)
    return sorted(pending, key=lambda note: (note.tick, -note.pitch, note.end, note.velocity))


def pair_performance(score, performance):
    score_by_pitch, perf_by_pitch = defaultdict(list), defaultdict(list)
    for i, note in enumerate(score):
        score_by_pitch[note.pitch].append(i)
    for i, note in enumerate(performance):
        perf_by_pitch[note.pitch].append(i)
    if {pitch: len(indices) for pitch, indices in score_by_pitch.items()} == {
            pitch: len(indices) for pitch, indices in perf_by_pitch.items()}:
        return {i: performance[j] for pitch, indices in score_by_pitch.items()
                for i, j in zip(indices, perf_by_pitch[pitch], strict=True)}

    # When exports omit strikes, align the complete streams before assigning any remaining same-pitch events.
    mapping = match_pitches(np.array([n.pitch for n in score]), np.array([n.pitch for n in performance]),
                            progress([n.start for n in score]), progress([n.start for n in performance]), .7)
    return {i: performance[j] for i, j in enumerate(mapping) if j >= 0}


def human_performance(job, score):
    with np.load(job['alignment']) as data:
        if job['corpus'] == 'ASAP23':
            indices = sorted(range(len(score)), key=lambda i: (round(score[i].start * 1000), score[i].pitch))
            if [score[i].pitch for i in indices] != data['pitch'].tolist():
                return pair_performance(score, read_notes(job['human']))
            return {i: midi.Note(start / 1000, (start + duration) / 1000, score[i].pitch, int(velocity))
                    for i, start, duration, velocity, segment in zip(
                        indices, data['start'], data['duration'], data['velocity'], data['segment'], strict=True)
                    if segment >= 0 and start >= 0 and velocity > 0}
        indices = sorted(range(len(score)), key=lambda i: (score[i].tick, score[i].pitch, score[i].end, score[i].velocity))
        performance = sorted(midi.read(job['human']), key=lambda n: (n.tick, n.pitch, n.end, n.velocity))
        # The refined MIDI contains the interpolated attacks and the audio plays them too.
        aligned = {i: performance[j] for i, j in zip(indices, data['perf_idx'], strict=True)
                   if 0 <= j < len(performance)}
        if any(note.pitch != score[i].pitch for i, note in aligned.items()):
            return pair_performance(score, read_notes(job['human']))
        return aligned


def model_score_indices(job, score):
    by_position = defaultdict(deque)
    for index, note in enumerate(score):
        by_position[note.tick, note.pitch].append(index)
    with np.load(job['coordinates']) as data:
        return [by_position[tick, pitch].popleft() if by_position[tick, pitch] else None
                for tick, pitch in zip(data['ticks'], data['pitch'], strict=True)]


def model_performance(score, played, indices):
    # PT2 and INSPIRE use normalized score notes, which can omit attacks from the source file.
    # Use those same score identities when the output shares their pitch counts.
    known = [index for index in indices if index is not None]
    if len(known) == len(indices) == len(played):
        if Counter(score[i].pitch for i in known) == Counter(note.pitch for note in played):
            aligned = pair_performance([score[i] for i in known], played)
            return {known[i]: note for i, note in aligned.items()}
    return pair_performance(score, played)


def render_audio(path, soundfont, target):
    temporary = target.with_suffix('.wav')
    subprocess.run(['fluidsynth', '-ni', '-F', str(temporary), '-r', '44100',
                    str(soundfont), str(path)], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(['ffmpeg', '-nostdin', '-loglevel', 'error', '-i', str(temporary),
                    '-c:a', 'libmp3lame', '-b:a', '96k', str(target)], check=True)
    temporary.unlink()


def generate(job, output, soundfont, refresh=False, recover_timing=False):
    target = output / job['id']
    completed = target / 'work.json'
    if completed.is_file() and not refresh:
        return read_json(completed)
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.melody-recital-', dir=output) as tmp:
        work = Path(tmp) / job['id']
        work.mkdir()
        score = read_notes(job['score'])
        indices = model_score_indices(job, score)
        geometry, width, height, staff_mid, attacks = score_layout(
            job['xml'], allow_hidden=True, recover_timing=recover_timing)
        mapping = pair_attacks(score, attacks)
        (work / 'score.svg').write_bytes(geometry)
        performances = []
        for key, label in [('human', 'Human'), ('score-midi', 'Score MIDI'), ('inspire', 'INSPIRE'), ('pt2', 'PT2')]:
            path = job['score' if key == 'score-midi' else key]
            played = score if key == 'score-midi' else read_notes(path)
            if key == 'human':
                aligned = human_performance(job, score)
            elif key == 'score-midi':
                aligned = dict(enumerate(score))
            else:
                aligned = model_performance(score, played, indices)
            matches = [(attacks[mapping[i]], note) for i, note in sorted(aligned.items()) if mapping[i] >= 0]
            matched_heads, matched_notes = zip(*matches)
            data = prepare_data(matched_heads, matched_notes, width, height, staff_mid,
                                end=max(note.end for note in played))
            data['anchors'] = [[int(mapping[i]), note.start] for i, note in sorted(aligned.items()) if mapping[i] >= 0]
            (work / f'{key}.json').write_text(json.dumps(data, separators=(',', ':')), encoding='utf-8')
            if not (target / f'{key}.mp3').is_file():
                render_audio(path, soundfont, work / f'{key}.mp3')
            performances.append(dict(id=key, label=label, matched=len(matches), scoreNotes=len(score),
                                     source=path.name))
        result = dict(id=job['id'], title=job['title'], corpus=job['corpus'], performances=performances)
        (work / 'work.json').write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
        if target.is_dir():
            for path in work.iterdir():
                if path.name != 'work.json':
                    path.replace(target / path.name)
            (work / 'work.json').replace(completed)
        else:
            work.rename(target)
        return result


def generate_isolated(job, output, soundfont, refresh):
    completed = output / job['id'] / 'work.json'
    if refresh or not completed.is_file():
        # A failure in the native engraver only affects the current work.
        command = [sys.executable, '-X', 'faulthandler', __file__, '--worker']
        result = subprocess.run(command, input=json.dumps([job, output, soundfont, refresh, False], default=str),
                                text=True)
        if result.returncode == -SIGSEGV:
            print(f'{job["id"]}: retrying native render with a separate MusicXML timing document', flush=True)
            result = subprocess.run(command, input=json.dumps([job, output, soundfont, refresh, True], default=str),
                                    text=True)
        result.check_returncode()
    return read_json(completed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project', type=Path, help='PianistTransformer repository')
    parser.add_argument('--soundfont', type=Path, required=True)
    parser.add_argument('--output', type=Path, default=Path(__file__).resolve().parents[2] / 'static/recitals')
    parser.add_argument('--jobs', type=int, default=3)
    parser.add_argument('--only', nargs='+', help='work IDs such as pc50-01')
    parser.add_argument('--refresh', action='store_true', help='recompute score and animation data for existing works')
    args = parser.parse_args()
    jobs = [job for job in work_sources(args.project.resolve()) if not args.only or job['id'] in args.only]
    if not jobs:
        parser.error('No selected works')
    args.output.mkdir(parents=True, exist_ok=True)
    errors = []
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        pending = {pool.submit(generate_isolated, job, args.output, args.soundfont.resolve(), args.refresh): job for job in jobs}
        for future in as_completed(pending):
            job = pending[future]
            try:
                result = future.result()
            except Exception as error:
                errors.append((job['id'], str(error)))
                print(f'{job["id"]} FAILED: {error}', flush=True)
            else:
                coverage = ' '.join(f'{p["id"]}:{p["matched"]}/{p["scoreNotes"]}' for p in result['performances'])
                print(f'{job["id"]} {coverage}', flush=True)
    titles = {job['id']: job['title'] for job in jobs}
    catalog = [read_json(path) for path in sorted(args.output.glob('*/work.json')) if not path.parent.name.startswith('.')]
    for work in catalog:
        if work['id'] in titles:
            work['title'] = titles[work['id']]
    temporary = args.output / 'index.tmp'
    temporary.write_text(json.dumps(catalog, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    temporary.replace(args.output / 'index.json')
    print(f'{len(catalog)} works available, {len(errors)} conversion failures', flush=True)
    if errors:
        raise SystemExit(1)


if __name__ == '__main__':
    if sys.argv[1:] == ['--worker']:
        job, output, soundfont, refresh, recover_timing = json.load(sys.stdin)
        for key in ('xml', 'score', 'human', 'alignment', 'inspire', 'coordinates', 'pt2'):
            job[key] = Path(job[key])
        generate(job, Path(output), Path(soundfont), refresh, recover_timing)
    else:
        main()

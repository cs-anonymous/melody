/** How high the raised print stands off the paper, in staff spaces: where heads glow and comets land. Live only: in
 * Blender the print is flat, settings.INK / settings.SPACE = 0.03 off the paper. */
export const INK = 0.1;

/** A song as prepare.py writes it, in page units (staff spaces, y up) and seconds from the first note. */
export interface Prepared {
	/** Shared score attack ID and the time this performance reaches it. */
	anchors?: [number, number][];
	page: { box: number };
	end: number;
	/** note, launch, land, origin x, origin y, target x, target y */
	flights: [number, number, number, number, number, number, number][];
	/** note, time, x, y: the heads a note is tied on to, lit when the music reaches them */
	held: [number, number, number, number][];
	/** note, start, end, then the four points of the tie's Bezier from its left end: a glint glides along it */
	ties: [number, number, number, number, number, number, number, number, number, number, number][];
	/** per note, by the index flights and held refer to: MIDI pitch, velocity (1-127), length in s */
	notes: [number, number, number][];
	/** one sample per frame from -lead: the page x looked at, and how far back the camera stands (1 = nearest) */
	camera: { centre: number[]; back: number[] };
	settings: {
		fps: number;
		lead: number;
		staffMid: number;
		camera: [number, number, number];
		lamp: [number, number, number];
		arc: number;
		maxArc: number;
	};
}

export function correspondingTime(from: Prepared, to: Prepared, time: number): number {
	if (time < 0 || !from.anchors || !to.anchors) return time;
	const target = new Map(to.anchors);
	let nearest = Infinity;
	let position = 0;
	for (const [id, start] of from.anchors) {
		const next = target.get(id);
		const distance = Math.abs(time - start);
		if (next !== undefined && distance < nearest) {
			nearest = distance;
			position = next;
		}
	}
	return position;
}

/** Where the camera looks and how far back it stands at song time t, between the per-frame samples. */
export function framingAt({ camera, settings }: Prepared, t: number): { centre: number; back: number } {
	const last = camera.centre.length - 1;
	const at = Math.min(Math.max((t + settings.lead) * settings.fps, 0), last);
	const i = Math.min(Math.floor(at), last - 1);
	const u = at - i;
	const mix = (v: number[]) => v[i] + (v[i + 1] - v[i]) * u;
	return { centre: mix(camera.centre), back: mix(camera.back) };
}

/** Song time from the first frame to the last. */
export const duration = ({ camera, settings }: Prepared) => ({
	start: -settings.lead,
	end: (camera.centre.length - 1) / settings.fps - settings.lead
});

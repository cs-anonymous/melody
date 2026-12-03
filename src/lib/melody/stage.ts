import * as THREE from 'three';
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
import { BokehPass } from 'three/addons/postprocessing/BokehPass.js';
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';
import { curtainAt } from './curtain';
import { createLights, type Lights } from './lights';
import { createPulse, noteLooks } from './looks';
import { duration, framingAt, INK, type Prepared } from './melody';
import { createPaper } from './paper';
import { scoreGeometry } from './score';

export type BackgroundLight = 'overhead' | 'camera';

export interface CameraView {
	elevation: number;
	fieldOfView: number;
	scoreTilt: number;
	backgroundLight: BackgroundLight;
	lightBrightness: number;
	lightTemperature: number;
}

export const CAMERA_ELEVATION = { min: 10, max: 90, initial: 60 };
export const CAMERA_FIELD_OF_VIEW = { min: 30, max: 100, initial: 70 };
export const SCORE_TILT = { min: -45, max: 45, initial: 10 };
export const LIGHT_BRIGHTNESS = { min: 0, max: 100, initial: 50 };
export const LIGHT_TEMPERATURE = { min: 2000, max: 10000, initial: 5000 };
export const CAMERA_PRESETS = [
	{ label: 'Preset 1', view: { elevation: CAMERA_ELEVATION.initial, fieldOfView: CAMERA_FIELD_OF_VIEW.initial, scoreTilt: SCORE_TILT.initial } },
	{ label: 'Preset 2', view: { elevation: 45, fieldOfView: 60, scoreTilt: 20 } }
] as const;
export const DEFAULT_CAMERA_VIEW: CameraView = {
	...CAMERA_PRESETS[0].view,
	backgroundLight: 'camera',
	lightBrightness: LIGHT_BRIGHTNESS.initial,
	lightTemperature: LIGHT_TEMPERATURE.initial
};
// a dim, neutral light high over the point looked at, falling off into the dark: the lit heads' pools do the real
// lighting
const FILL = new THREE.Color(0.9, 0.92, 1.0);
const FILL_POWER = 30; // candela
const FILL_AT = new THREE.Vector3(-3, 0, 10); // from the point looked at
// as the camera backs off, the fill rises (its pool widens) by this power of how far back: part way, so a wide shot
// shows more of the score lit while the dark still closes in round it
const FILL_SPREAD = 0.6;
const BLOOM = 0.25;
// how much the fill and the glow swell as the music lands: the room breathes with it
const FILL_SWELL = 0.4; // share of FILL_POWER
const BLOOM_SWELL = 0.3;
const INK_COLOUR = new THREE.Color(0.006, 0.006, 0.006);
const STAFF_COLOUR = new THREE.Color(0.015, 0.015, 0.015); // the staff lines a shade lighter and matte, as in build.py

/** Tanner Helland's approximation of a black-body colour in sRGB. */
function setLightTemperature(color: THREE.Color, kelvin: number) {
	const temperature = kelvin / 100;
	const red = temperature <= 66 ? 255 : 329.698727446 * (temperature - 60) ** -0.1332047592;
	const green = temperature <= 66
		? 99.4708025861 * Math.log(temperature) - 161.1195681661
		: 288.1221695283 * (temperature - 60) ** -0.0755148492;
	const blue = temperature >= 66 ? 255 : 138.5177312231 * Math.log(temperature - 10) - 305.0447927307;
	const channel = (value: number) => THREE.MathUtils.clamp(value / 255, 0, 1);
	color.setRGB(channel(red), channel(green), channel(blue), THREE.SRGBColorSpace);
}

export interface Stage {
	setView(view: CameraView): void;
	/** Shows a song: its score on the paper, its comets and heads. */
	show(song: Prepared, svg: string): void;
	/** Shows nothing: the song was taken away. */
	clear(): void;
	dispose(): void;
}

/** The melody on the page, live: the score on paper, the comets, a dim fill light and the camera following the music,
 * as built by blender/melody-bounce/build.py. Coordinates are page units (staff spaces), z up, as in Blender.
 * time() is the song time to draw each frame. */
export function createStage(host: HTMLElement, time: () => number): Stage {
	// no multisampling of its own: the canvas only ever gets the composer's finished picture, a single quad
	const renderer = new THREE.WebGLRenderer({ antialias: false });
	renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
	renderer.toneMapping = THREE.AgXToneMapping; // as in the Blender render
	host.appendChild(renderer.domElement);

	const scene = new THREE.Scene();
	scene.background = new THREE.Color(0, 0, 0);
	const camera = new THREE.PerspectiveCamera(30, 1, 0.5, 3000);
	let view = DEFAULT_CAMERA_VIEW;
	const updateProjection = () => {
		const horizontalHalfAngle = THREE.MathUtils.degToRad(view.fieldOfView / 2);
		camera.fov = THREE.MathUtils.radToDeg(2 * Math.atan(Math.tan(horizontalHalfAngle) / camera.aspect));
		camera.updateProjectionMatrix();
	};
	const fill = new THREE.PointLight(FILL, FILL_POWER, 0, 2);
	const scoreLight = new THREE.DirectionalLight(0xffffff, 0);
	const focusLight = new THREE.PointLight(0xffffff, 0);
	scoreLight.position.set(0, 0, 1);
	setLightTemperature(scoreLight.color, DEFAULT_CAMERA_VIEW.lightTemperature);
	focusLight.color.copy(scoreLight.color);
	scene.add(fill, scoreLight, scoreLight.target, focusLight);
	const paper = createPaper(renderer.capabilities.getMaxAnisotropy());
	// glossy, as printing ink dries: its chamfered edges catch the fill and the glows; the staff lines under it matte
	const ink = new THREE.Mesh(new THREE.BufferGeometry(), [
		new THREE.MeshStandardMaterial({ color: INK_COLOUR, roughness: 0.3 }),
		new THREE.MeshStandardMaterial({ color: STAFF_COLOUR, roughness: 0.6 })
	]);
	scene.add(paper.mesh, ink);
	const overlay = new THREE.Scene(); // the comets, after the depth of field
	let song: Prepared | undefined;
	let scoreSvg: string | undefined;
	let lights: Lights | undefined;
	let pulse = (_t: number) => 0;

	// MSAA where the scene is drawn: the staff lines are thin. Only there: the composer's other buffer gets the glowing
	// comets and full-screen passes, which don't need it, and at retina size each MSAA buffer is ~350 MB; the bloom
	// blending into one costs 5 ms a frame. The first pass draws into the read buffer (its clone of the target).
	const target = new THREE.WebGLRenderTarget(1, 1, { type: THREE.HalfFloatType });
	const composer = new EffectComposer(renderer, target);
	composer.readBuffer.samples = 4;
	composer.addPass(new RenderPass(scene, camera));
	const focus = new BokehPass(scene, camera, { focus: 30, aperture: 0.00025, maxblur: 0.004 });
	composer.addPass(focus);
	const comets = new RenderPass(overlay, camera);
	comets.clear = false;
	composer.addPass(comets);
	const bloom = new UnrealBloomPass(new THREE.Vector2(1, 1), BLOOM, 0, 1.2);
	// a glow hugging the lights, as Blender's: the widest blurs would spread hundreds of lit heads into a haze
	bloom.compositeMaterial.uniforms.bloomFactors.value = [1.0, 0.45, 0.08, 0.01, 0.0];
	composer.addPass(bloom);
	composer.addPass(new OutputPass());

	const buffer = new THREE.Vector2();
	const resize = () => {
		const { clientWidth: w, clientHeight: h } = host;
		if (!w || !h) return;
		renderer.setSize(w, h);
		composer.setSize(w, h);
		camera.aspect = w / h;
		updateProjection();
		lights?.setViewHeight(renderer.getDrawingBufferSize(buffer).y);
	};
	const observer = new ResizeObserver(resize);
	observer.observe(host);
	resize();

	const offset = new THREE.Vector3();
	const right = new THREE.Vector3();
	const up = new THREE.Vector3();
	const backward = new THREE.Vector3();
	const orientation = new THREE.Matrix4();
	renderer.setAnimationLoop(() => {
		if (!song || !lights) return;
		const t = time();
		const { settings } = song;
		const curtain = curtainAt(duration(song), t);
		const { centre, back: framed } = framingAt(song, t);
		const back = framed * curtain.back;
		// Orbit around the point on the score while keeping the framing distance and direction along the paper.
		const [x, y, z] = settings.camera;
		const distance = Math.hypot(x, y, z) * back;
		const elevation = THREE.MathUtils.degToRad(view.elevation);
		const heightRatio = Math.sin(elevation);
		const azimuthLength = Math.hypot(x, y);
		const alongPaper = view.elevation === 90 ? 0 : Math.cos(elevation) / azimuthLength;
		backward.set(x * alongPaper, y * alongPaper, heightRatio);
		offset.copy(backward).multiplyScalar(distance);
		camera.position.set(centre, settings.staffMid, 0).add(offset);
		// Use the same screen-right direction at every elevation, including directly overhead.
		right.set(-y / azimuthLength, x / azimuthLength, 0);
		up.crossVectors(backward, right);
		camera.quaternion.setFromRotationMatrix(orientation.makeBasis(right, up, backward));
		// Measure the projected +X axis at the aim point, then roll to the requested screen angle.
		const projectedTilt = Math.atan2(-x * heightRatio, -y);
		camera.rotateZ(projectedTilt - THREE.MathUtils.degToRad(view.scoreTilt));
		if (view.backgroundLight === 'camera') {
			focusLight.position.set(centre, settings.staffMid, distance);
			// Keep brightness at the aim point consistent as the source moves closer or farther away.
			focusLight.intensity = (view.lightBrightness / 100) * distance ** 2;
		}
		(focus.uniforms as { focus: { value: number } }).focus.value = distance;
		const spread = back ** FILL_SPREAD;
		fill.position.set(centre, settings.staffMid, 0).addScaledVector(FILL_AT, spread);
		const swell = pulse(t);
		// spread squared: as bright where it falls straight down, however high it rises
		fill.intensity = FILL_POWER * spread * spread * (1 + FILL_SWELL * swell);
		bloom.strength = BLOOM + BLOOM_SWELL * swell;
		renderer.toneMappingExposure = curtain.light; // read by the output pass: the glows and comets dim with the rest
		lights.setTime(t);
		composer.render();
	});

	return {
		setView(next) {
			const projectionChanged = view.fieldOfView !== next.fieldOfView;
			view = next;
			if (projectionChanged) updateProjection();
			scoreLight.intensity = next.backgroundLight === 'overhead' ? next.lightBrightness / 100 : 0;
			focusLight.intensity = 0;
			setLightTemperature(scoreLight.color, next.lightTemperature);
			focusLight.color.copy(scoreLight.color);
		},
		show(next, svg) {
			song = next;
			if (scoreSvg !== svg) {
				const geometry = scoreGeometry(svg, INK);
				ink.geometry.dispose();
				ink.geometry = geometry;
				gpuOnly(ink);
				paper.fit(next.page.box);
				scoreSvg = svg;
			}
			if (lights) {
				scene.remove(lights.paper);
				overlay.remove(lights.overlay);
				lights.dispose();
			}
			const looks = noteLooks(next);
			lights = createLights(next, looks);
			lights.setViewHeight(renderer.getDrawingBufferSize(buffer).y);
			gpuOnly(lights.paper);
			gpuOnly(lights.overlay);
			pulse = createPulse(next, looks);
			scene.add(lights.paper);
			overlay.add(lights.overlay);
		},
		clear() {
			song = undefined; // the loop stops drawing, so black once
			renderer.setRenderTarget(null);
			renderer.clear();
		},
		dispose() {
			renderer.setAnimationLoop(null);
			observer.disconnect();
			lights?.dispose();
			paper.dispose();
			ink.geometry.dispose();
			for (const m of ink.material) m.dispose();
			focus.dispose();
			bloom.dispose();
			composer.dispose();
			target.dispose();
			renderer.dispose();
			renderer.domElement.remove();
		}
	};
}

/** Lets the CPU copy of every vertex buffer under root go once it is on the GPU: nothing reads them back, and a long
 * song's score and comets are tens of MB. */
function gpuOnly(root: THREE.Object3D) {
	root.traverse((o) => {
		const g = (o as THREE.Mesh).geometry;
		if (!g) return;
		g.computeBoundingSphere(); // frustum culling needs it, and can't work it out once the vertices are gone
		for (const a of Object.values(g.attributes)) (a as THREE.BufferAttribute).onUpload(release);
		g.index?.onUpload(release);
	});
}

function release(this: THREE.BufferAttribute) {
	(this as { array: unknown }).array = null;
}

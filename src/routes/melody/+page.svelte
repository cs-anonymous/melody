<script lang="ts">
	import { onMount } from 'svelte';
	import { page } from '$app/state';
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import {
		CAMERA_ELEVATION, CAMERA_FIELD_OF_VIEW, CAMERA_PRESETS, DEFAULT_CAMERA_VIEW, LIGHT_BRIGHTNESS, LIGHT_TEMPERATURE,
		SCORE_TILT, createStage, type CameraView, type Stage
	} from '#lib/melody/stage.ts';
	import { createPlayback, type Playback } from '#lib/melody/playback.ts';
	import { correspondingTime, duration, type Prepared } from '#lib/melody/melody.ts';
	import Player from '#lib/melody/player/Player.svelte';
	import SongPicker from '#lib/melody/player/SongPicker.svelte';
	import Shortcuts from '#lib/melody/player/Shortcuts.svelte';
	import AddSong from '#lib/melody/player/AddSong.svelte';
	import Card from '#lib/melody/player/Card.svelte';
	import { screenAt, withCurtain } from '#lib/melody/curtain.ts';
	import { actionFor, SHORTCUTS, type Action } from '#lib/melody/player/shortcuts.ts';
	import { library, recitalFiles, type Recital } from '#lib/melody/library.ts';
	import { SKINS, skinAfter, type Skin } from '#lib/melody/player/skins.ts';
	import { AFTERWARDS, afterwardsAfter, songAfter, stepFrom, type Afterwards } from '#lib/melody/player/afterwards.ts';

	const IDLE = 3000; // ms without the pointer moving before the playing player fades away
	const lightControls = [
		{ key: 'lightBrightness', label: 'Brightness', range: LIGHT_BRIGHTNESS, unit: '%', step: 1 },
		{ key: 'lightTemperature', label: 'Color temperature', range: LIGHT_TEMPERATURE, unit: ' K', step: 100 }
	] as const;
	const SKIP = 5; // s the arrow keys jump
	const TITLE = 3000; // ms a song played on to shows its title before it starts
	const RESTARTS = 3; // s into a song after which previous goes back to its start, as on a music player
	const SLOW = 300; // ms a song may take to open before the loading card shows: a prepared one opens without a flash
	const base = resolve('/').slice(0, -1);
	const songsAt = library(import.meta.env.DEV, base);
	const NO_SONGS = songsAt.editable ? 'No songs yet: press A to add a .mid, or drop one on the page.' : 'No songs published yet.';
	// the built site plays only published songs: adding one is `pnpm dev` on the machine with Python and LilyPond
	const shortcuts = SHORTCUTS.filter((s) => songsAt.editable || s.action !== 'add');

	let host: HTMLDivElement;
	let stage: Stage | undefined;
	let audio: AudioContext | undefined;
	let playback = $state.raw<Playback>();
	let songs = $state.raw<string[]>([]);
	let song = $state('');
	let recitals = $state.raw<Recital[]>([]);
	let version = $state('');
	let displayed: { song: string; data: Prepared; svg: string } | undefined;
	const works = $derived(Object.fromEntries(recitals.map((work) => [work.id, work])));
	const title = $derived(works[song]?.title ?? song.replaceAll('-', ' '));
	let span = $state.raw({ start: 0, end: 0 });
	let now = $state(0);
	let playing = $state(false);
	let preparing = $state(false);
	let slow = $state(false);
	let waited = $state(0);
	let error = $state('');
	let loading = 0;
	let skin = $state<Skin>(SKINS[0].id);
	let afterwards = $state<Afterwards>('stop');
	let hidden = $state(false);
	let idle = $state(false);
	let hover = $state(false);
	let picking = $state(false);
	let helping = $state(false);
	let adding = $state(false);
	// a touch screen: one look (Hairline), no messages, the keys' controls on the player. No keys there.
	let touch = $state(false);
	let canFull = $state(false);
	let fullscreen = $state(false);
	let cameraOpen = $state(false);
	let cameraView = $state.raw<CameraView>(DEFAULT_CAMERA_VIEW);
	let toast = $state('');
	let idleTimer: ReturnType<typeof setTimeout> | undefined;
	let toastTimer: ReturnType<typeof setTimeout> | undefined;
	let slowTimer: ReturnType<typeof setTimeout> | undefined;
	let waitTimer: ReturnType<typeof setInterval> | undefined;
	let titleTimer: ReturnType<typeof setTimeout> | undefined;
	let chooser: HTMLInputElement;
	const away = $derived(hidden || (playing && idle && !hover && !picking && !helping && !adding && !cameraOpen));
	const screen = $derived(preparing ? (slow ? 'loading' : undefined) : screenAt({ playing, t: now, run: span }));

	async function fetchOk(url: string, init?: RequestInit) {
		const res = await fetch(url, init);
		if (!res.ok) throw new Error((await res.json().catch(() => null))?.message ?? res.statusText);
		return res;
	}

	/** Prepares the song if it needs to (the server runs prepare.py), then shows it at its start, paused; `playOn`: it
	 * starts by itself once its title has shown. */
	async function load(name: string, playOn = false, preferred = version, at?: number) {
		const work = works[name];
		const next = work?.performances.find(({ id }) => id === preferred) ??
			work?.performances.find(({ id }) => id === 'inspire') ?? work?.performances[0];
		const previous = displayed?.song === name ? displayed : undefined;
		version = next?.id ?? '';
		const ticket = ++loading;
		clearTimeout(titleTimer);
		playback?.dispose();
		playback = undefined;
		error = '';
		setPreparing(true);
		try {
			const files = next ? recitalFiles(name, next.id, base) : songsAt.files(name);
			const [data, svg, wav]: [Prepared, string, ArrayBuffer] = await Promise.all([
				fetchOk(files.data).then((r) => r.json()),
				previous?.svg ?? fetchOk(files.score).then((r) => r.text()),
				fetchOk(files.audio).then((r) => r.arrayBuffer())
			]);
			const sound = await audio!.decodeAudioData(wav);
			if (ticket !== loading) return; // another song was picked meanwhile
			stage!.show(data, svg);
			displayed = { song: name, data, svg };
			span = withCurtain(duration(data));
			// at the end, from inside the frame asking the time: what comes next waits for that frame to finish
			playback = createPlayback(sound, audio!, span.start, span.end, () => setTimeout(playAfter));
			if (previous && at !== undefined) {
				playback.seek(correspondingTime(previous.data, data, at));
				if (playOn) playback.play();
			} else if (playOn) titleTimer = setTimeout(() => playback?.play(), TITLE);
			setPreparing(false);
			const params = new URLSearchParams({ song: name });
			if (next) params.set('performance', next.id);
			void goto(`?${params}`, { shallow: true, replace: true });
		} catch (e) {
			if (ticket !== loading) return;
			setPreparing(false);
			span = { start: 0, end: 0 };
			error = `${name}: ${(e as Error).message}`;
		}
	}

	function setPreparing(on: boolean) {
		preparing = on;
		slow = false;
		waited = 0;
		clearTimeout(slowTimer);
		clearInterval(waitTimer);
		if (!on) return;
		slowTimer = setTimeout(() => (slow = true), SLOW);
		waitTimer = setInterval(() => waited++, 1000);
	}

	// either takes over from a song waiting to start by itself
	const toggle = () => (clearTimeout(titleTimer), playback?.playing ? playback.pause() : playback?.play());
	const seek = (t: number) => (clearTimeout(titleTimer), playback?.seek(t));
	// from the playback's own clock, not `now`: that only catches up on the next frame, and keys can repeat faster
	const skip = (by: number) => playback && seek(playback.time() + by);

	/** A message for a moment. `always`: a failure, shown on a touch screen too; there, what a tap did shows itself. */
	function say(text: string, always = false) {
		if (touch && !always) return;
		toast = text;
		clearTimeout(toastTimer);
		toastTimer = setTimeout(() => (toast = ''), 2200);
	}

	function wake() {
		idle = false;
		clearTimeout(idleTimer);
		idleTimer = setTimeout(() => (idle = true), IDLE);
	}

	function pick(name: string) {
		picking = false;
		if (name === song) return;
		song = name;
		load(name);
	}

	function pickVersion(value: string) {
		if (value !== version) void load(song, playback?.playing, value, playback?.time());
	}

	async function readLibrary() {
		const [builtIn, catalog] = await Promise.all([
			fetchOk(songsAt.list).then((r) => r.json()) as Promise<string[]>,
			fetch(`${base}/recitals/index.json`, { cache: 'no-store' }).then(async (r): Promise<Recital[]> =>
				r.status === 404 ? [] : r.ok ? await r.json() : Promise.reject(new Error(r.statusText)))
		]);
		recitals = catalog;
		return [...catalog.map((work) => work.id), ...builtIn];
	}

	/** The song `by` along, wrapping round, playing on if one plays now; previous, past its first seconds, goes back to
	 * its start instead. */
	function step(by: 1 | -1) {
		if (!songs.length || !playback) return;
		const to = stepFrom(songs, song, by, playback.time() - span.start, RESTARTS);
		if ('restart' in to) return seek(span.start);
		const playOn = playback.playing;
		song = to.song;
		load(to.song, playOn);
	}

	/** A song has played to its end: what comes after it, as `afterwards` says. */
	function playAfter() {
		const next = songAfter(songs, song, afterwards);
		if (!next) return;
		if (next === song) return playback?.play();
		song = next;
		load(next, true);
	}

	function setAfterwards(next: Afterwards) {
		afterwards = next;
		localStorage.setItem('melody.afterwards', next);
		say(`After each song: ${AFTERWARDS.find((a) => a.id === next)!.then}`);
		if (screen === 'end') playAfter(); // the end card's "L keep playing" means now
	}

	/** Saves a dropped or chosen .mid as a new song and opens it; the server says what's wrong with one it won't take. */
	async function addSong(file: File) {
		picking = adding = false;
		say(`Adding ${file.name}…`);
		try {
			const form = new FormData();
			form.append('file', file);
			const res = await fetch(songsAt.list, { method: 'POST', body: form });
			const body = await res.json().catch(() => null);
			if (!res.ok) throw new Error(body?.message ?? res.statusText);
			songs = await readLibrary();
			say(`Added ${body.song}`);
			pick(body.song);
		} catch (e) {
			say(`${file.name}: ${(e as Error).message}`, true);
		}
	}

	/** Moves a song to the Trash; when it is the one playing, the next takes its place. */
	async function deleteSong(name: string) {
		try {
			await fetchOk(songsAt.files(name).data, { method: 'DELETE' });
			const at = songs.indexOf(name);
			songs = await readLibrary();
			say(`Moved ${name.replaceAll('-', ' ')} to the Trash`);
			if (name !== song) return;
			song = songs[Math.min(at, songs.length - 1)] ?? '';
			if (song) return load(song);
			loading++; // a load still on its way shows nothing
			playback?.dispose();
			playback = undefined;
			setPreparing(false);
			span = { start: 0, end: 0 };
			now = 0; // the stage's loop, which keeps it, stops with the clear
			stage?.clear();
			error = NO_SONGS;
		} catch (e) {
			say(`${name}: ${(e as Error).message}`, true);
		}
	}

	const openAdding = () => ((picking = helping = false), (adding = true));

	const dragsFiles = (e: DragEvent) => !!e.dataTransfer?.types.includes('Files');

	function onDrop(e: DragEvent) {
		if (!dragsFiles(e)) return;
		e.preventDefault(); // even where it can't be added: the browser would leave the page to open the file
		if (!songsAt.editable) return say('Songs are added where the site is built from: see the README', true);
		const file = e.dataTransfer!.files[0];
		if (file) addSong(file);
	}

	function setSkin(next: Skin) {
		if (touch) return; // one look on a touch screen
		skin = next;
		localStorage.setItem('melody.skin', next);
		const i = SKINS.findIndex((s) => s.id === next);
		say(`${i + 1}/${SKINS.length} · ${SKINS[i].name}: ${SKINS[i].intent}`);
	}

	const actions: Record<Action, () => void> = {
		toggle,
		back: () => skip(-SKIP),
		forward: () => skip(SKIP),
		restart: () => seek(span.start),
		next: () => songs.length && pick(songs[(songs.indexOf(song) + 1) % songs.length]),
		previous: () => songs.length && pick(songs[(songs.indexOf(song) - 1 + songs.length) % songs.length]),
		afterwards: () => setAfterwards(afterwardsAfter(afterwards)),
		songs: () => ((helping = false), (picking = true)),
		add: () => songsAt.editable && openAdding(),
		hide: () => {
			hidden = !hidden;
			if (hidden) say('Player hidden · H or a tap on the scene to show it');
		},
		fullscreen: () =>
			void (document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen()).catch((e: Error) =>
				say(`Full screen: ${e.message}`, true)
			),
		skin: () => setSkin(skinAfter(skin, 1)),
		skinBack: () => setSkin(skinAfter(skin, -1)),
		help: () => ((picking = adding = false), (helping = !helping)),
		close: () => (picking = helping = adding = false)
	};

	function onKey(e: KeyboardEvent) {
		const t = e.target;
		if (cameraOpen && (e.key === 'Escape' || (t instanceof HTMLElement && t.closest('#melody-camera-settings')))) return;
		const target = t instanceof HTMLSelectElement || (t instanceof HTMLInputElement && t.type !== 'range') ? 'text' : t instanceof HTMLButtonElement ? 'button' : 'other';
		const action = actionFor(e, target);
		if (!action || ((picking || adding) && action !== 'close')) return;
		e.preventDefault();
		wake();
		actions[action]();
	}

	function setCameraView(view: CameraView) {
		cameraView = view;
		stage?.setView(view);
		for (const [key, value] of Object.entries(view)) {
			localStorage.setItem(`melody.camera.${key}`, String(value));
		}
	}

	function savedCameraValue(key: Exclude<keyof CameraView, 'backgroundLight'>, range: { min: number; max: number; initial: number }) {
		const stored = localStorage.getItem(`melody.camera.${key}`);
		const value = stored === null ? range.initial : Number(stored);
		return value >= range.min && value <= range.max ? value : range.initial;
	}

	onMount(() => {
		touch = !matchMedia('(hover: hover) and (pointer: fine)').matches;
		canFull = document.fullscreenEnabled; // false on an iPhone: Safari there lets only a video fill the screen
		const saved = localStorage.getItem('melody.skin');
		if (saved && !touch) skin = skinAfter(saved, 0);
		const after = localStorage.getItem('melody.afterwards');
		afterwards = AFTERWARDS.find((a) => a.id === after)?.id ?? 'stop';
		wake();
		audio = new AudioContext();
		stage = createStage(host, () => {
			const t = playback?.time() ?? span.start;
			now = t;
			playing = playback?.playing ?? false;
			return t;
		});
		const backgroundLight = localStorage.getItem('melody.camera.backgroundLight');
		cameraView = {
			elevation: savedCameraValue('elevation', CAMERA_ELEVATION),
			fieldOfView: savedCameraValue('fieldOfView', CAMERA_FIELD_OF_VIEW),
			scoreTilt: savedCameraValue('scoreTilt', SCORE_TILT),
			backgroundLight: backgroundLight === 'camera' || backgroundLight === 'overhead' ? backgroundLight : DEFAULT_CAMERA_VIEW.backgroundLight,
			lightBrightness: savedCameraValue('lightBrightness', LIGHT_BRIGHTNESS),
			lightTemperature: savedCameraValue('lightTemperature', LIGHT_TEMPERATURE)
		};
		stage.setView(cameraView);
		readLibrary()
			.then((list: string[]) => {
				songs = list;
				const wanted = page.url.searchParams.get('song');
				song = wanted && list.includes(wanted) ? wanted : list.includes('pc50-01') ? 'pc50-01' : list[0] ?? '';
				if (song) load(song, false, page.url.searchParams.get('performance') ?? '');
				else error = NO_SONGS;
			})
			.catch((e: Error) => (error = `Songs: ${e.message}`));
		return () => {
			clearTimeout(idleTimer);
			clearTimeout(toastTimer);
			clearTimeout(titleTimer);
			setPreparing(false);
			loading++;
			playback?.dispose();
			stage?.dispose();
			void audio?.close();
		};
	});
</script>

<svelte:head><title>Melody</title></svelte:head>
<svelte:window
	onkeydown={onKey}
	onpointermove={wake}
	onpointerdown={wake}
	onfullscreenchange={() => (fullscreen = !!document.fullscreenElement)}
	ondragover={(e) => dragsFiles(e) && e.preventDefault()}
	ondrop={onDrop}
/>

<!-- a tap on the scene brings a hidden player back, as H does -->
<!-- svelte-ignore a11y_no_static_element_interactions -->
<div class="stage" class:quiet={away} bind:this={host} onpointerdown={() => (hidden = false)}></div>

<div class="melody" data-skin={skin}>
	<Player
		song={title}
		performances={works[song]?.performances}
		{version}
		onPerformance={pickVersion}
		ready={!!playback}
		{playing}
		{now}
		{span}
		{away}
		bind:hover
		onToggle={toggle}
		onSeek={seek}
		onSongs={() => (picking = true)}
		{afterwards}
		{fullscreen}
		onPrevious={touch ? () => step(-1) : undefined}
		onNext={touch ? () => step(1) : undefined}
		onAfterwards={touch ? actions.afterwards : undefined}
		onFullscreen={touch && canFull ? actions.fullscreen : undefined}
	/>
	<div id="melody-camera-settings" class="camera-settings" popover role="group" aria-labelledby="melody-camera-title"
		ontoggle={(event) => (cameraOpen = event.newState === 'open')}>
		<div class="camera-heading">
			<h2 id="melody-camera-title">Camera settings</h2>
			<button type="button" popovertarget="melody-camera-settings" popovertargetaction="hide" aria-label="Close camera settings">×</button>
		</div>
		<div class="camera-presets" role="group" aria-label="Camera presets">
			{#each CAMERA_PRESETS as { label, view } (label)}
				<button type="button"
					aria-pressed={cameraView.elevation === view.elevation && cameraView.fieldOfView === view.fieldOfView && cameraView.scoreTilt === view.scoreTilt}
					onclick={() => setCameraView({ ...cameraView, ...view })}>{label}</button>
			{/each}
		</div>
		<div class="camera-label">
			<label for="melody-camera-angle">View angle</label>
			<output for="melody-camera-angle">{cameraView.elevation}°</output>
		</div>
		<input id="melody-camera-angle" type="range" min={CAMERA_ELEVATION.min} max={CAMERA_ELEVATION.max} value={cameraView.elevation}
			oninput={(event) => setCameraView({ ...cameraView, elevation: event.currentTarget.valueAsNumber })} />
		<div class="camera-label">
			<label for="melody-camera-fov">Field of view</label>
			<output for="melody-camera-fov">{cameraView.fieldOfView}°</output>
		</div>
		<input id="melody-camera-fov" type="range" min={CAMERA_FIELD_OF_VIEW.min} max={CAMERA_FIELD_OF_VIEW.max} value={cameraView.fieldOfView}
			oninput={(event) => setCameraView({ ...cameraView, fieldOfView: event.currentTarget.valueAsNumber })} />
		<div class="camera-label">
			<label for="melody-camera-scoreTilt">Score tilt</label>
			<output for="melody-camera-scoreTilt">{cameraView.scoreTilt}°</output>
		</div>
		<input id="melody-camera-scoreTilt" type="range" min={SCORE_TILT.min} max={SCORE_TILT.max} value={cameraView.scoreTilt}
			oninput={(event) => setCameraView({ ...cameraView, scoreTilt: event.currentTarget.valueAsNumber })} />
		<label class="camera-label light-mode" for="melody-camera-light-mode">Background light</label>
		<select id="melody-camera-light-mode" value={cameraView.backgroundLight}
			onchange={(event) => setCameraView({ ...cameraView, backgroundLight: event.currentTarget.value === 'camera' ? 'camera' : 'overhead' })}>
			<option value="overhead">Overhead directional light</option>
			<option value="camera">Focus point light</option>
		</select>
		{#each lightControls as { key, label, range, unit, step } (key)}
			<div class="camera-label">
				<label for="melody-camera-{key}">{label}</label>
				<output for="melody-camera-{key}">{cameraView[key]}{unit}</output>
			</div>
			<input id="melody-camera-{key}" type="range" min={range.min} max={range.max} {step} value={cameraView[key]}
				oninput={(event) => setCameraView({ ...cameraView, [key]: event.currentTarget.valueAsNumber })} />
		{/each}
		<button type="button" class="camera-reset" onclick={() => setCameraView(DEFAULT_CAMERA_VIEW)}>Reset view</button>
	</div>

	{#if picking}<SongPicker {songs} {works} current={song} onPick={pick} onClose={() => (picking = false)} onAdd={songsAt.editable ? openAdding : undefined} onDelete={songsAt.editable ? deleteSong : undefined} />{/if}
	<input
		class="chooser"
		type="file"
		accept=".mid,.midi,audio/midi,audio/x-midi"
		aria-label="Add a song"
		bind:this={chooser}
		onchange={(e) => {
			const file = e.currentTarget.files?.[0];
			e.currentTarget.value = ''; // so choosing the same file again still counts
			if (file) addSong(file);
		}}
	/>
	{#if helping}<Shortcuts {shortcuts} onClose={() => (helping = false)} />{/if}
	{#if adding}<AddSong onChoose={() => chooser.click()} onClose={() => (adding = false)} />{/if}

	<Card {screen} song={title} {waited} {afterwards} />

	<div class="status" role="status">
		{#if error}<span class="toast error">{error}</span>{/if}
		{#if toast}<span class="toast">{toast}</span>{/if}
	</div>
</div>

<style>
	.camera-settings {
		inset: max(16px, env(safe-area-inset-top)) max(16px, env(safe-area-inset-right)) auto auto;
		box-sizing: border-box;
		width: min(300px, calc(100vw - 32px));
		max-height: calc(100dvh - 32px);
		overflow-y: auto;
		margin: 0;
		padding: 16px;
		border: 1px solid rgb(255 255 255 / 20%);
		border-radius: 12px;
		background: #191817;
		color: #f4ead6;
		box-shadow: 0 12px 35px rgb(0 0 0 / 45%);
	}

	.camera-heading, .camera-label, .camera-presets {
		display: flex;
		align-items: center;
		gap: 8px;
	}

	.camera-heading, .camera-label {
		justify-content: space-between;
	}

	.camera-heading h2 {
		margin: 0;
		font-size: 15px;
	}

	.camera-label, .camera-presets {
		margin-top: 12px;
	}

	.camera-label output {
		font-variant-numeric: tabular-nums;
	}

	.camera-settings input {
		width: 100%;
		margin: 5px 0;
		accent-color: #e2bd72;
	}

	.camera-settings button {
		padding: 4px 9px;
		border: 1px solid rgb(255 255 255 / 20%);
		border-radius: 5px;
		background: transparent;
		color: inherit;
		font: inherit;
		cursor: pointer;
	}

	.camera-settings select {
		box-sizing: border-box;
		width: 100%;
		margin-top: 4px;
		padding: 5px 7px;
		border: 1px solid rgb(255 255 255 / 20%);
		border-radius: 5px;
		background: #242220;
		color: inherit;
		font: inherit;
	}

	.camera-settings button[aria-pressed='true'] {
		background: rgb(226 189 114 / 20%);
	}

	.camera-reset {
		margin-top: 9px;
	}
	:global(html, body) {
		margin: 0;
		height: 100%;
		overflow: hidden;
		background: #030304;
		font: 14px/1.4 -apple-system, system-ui, sans-serif;
		color: #e2bd72;
	}
	.stage {
		position: fixed;
		inset: 0;
	}
	.stage.quiet {
		cursor: none;
	}
	.chooser {
		display: none;
	}
</style>

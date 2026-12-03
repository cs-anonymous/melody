<script lang="ts">
	import { untrack } from 'svelte';
	import { asset } from '$app/paths';
	import type { Recital } from '../library';

	interface Props {
		songs: string[];
		works?: Record<string, Recital>;
		current: string;
		onPick: (song: string) => void;
		onClose: () => void;
		/** asks for a .mid to add to the songs; without it, songs can't be added */
		onAdd?: () => void;
		/** moves the song to the Trash; without it, songs can't be deleted */
		onDelete?: (song: string) => void;
	}

	let { songs, works = {}, current, onPick, onClose, onAdd, onDelete }: Props = $props();

	let query = $state('');
	let corpus = $state('');
	let field: HTMLInputElement;
	const title = (id: string) => works[id]?.title ?? id.replaceAll('-', ' ');
	const shown = $derived(songs.filter((id) => {
		if (corpus && (works[id]?.corpus ?? 'Melody') !== corpus) return false;
		const terms = query.toLowerCase().trim().split(/\s+/);
		const search = (title(id) + ' ' + id).toLowerCase();
		return terms.every((term) => search.includes(term));
	}));
	// starts on the song playing; from then on, where the keys or the pointer move it
	let at = $state(untrack(() => Math.max(songs.indexOf(current), 0)));
	const chosen = $derived(Math.min(at, shown.length - 1));

	// not on a touch screen: its keyboard would open over the songs
	$effect(() => void (matchMedia('(pointer: fine)').matches && field.focus()));

	function onKey(e: KeyboardEvent) {
		if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
			e.preventDefault();
			at = (chosen + (e.key === 'ArrowDown' ? 1 : -1) + shown.length) % Math.max(shown.length, 1);
		} else if (e.key === 'Enter' && shown[chosen]) onPick(shown[chosen]);
		else if (e.key === 'Backspace' && e.metaKey && onDelete && shown[chosen] && !works[shown[chosen]]) {
			e.preventDefault(); // Finder's Move to Trash, not clearing the search
			onDelete(shown[chosen]);
		}
		else if (e.key === 'Escape') onClose();
	}
</script>

<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
<div class="backdrop" onclick={onClose}>
	<div class="panel picker" role="dialog" aria-label="Songs" tabindex="-1" onclick={(e) => e.stopPropagation()}>
		<label class="find"><input
			bind:this={field}
			bind:value={query}
			oninput={() => (at = 0)}
			onkeydown={onKey}
			placeholder="Find a song…"
			aria-label="Find a song"
			aria-controls="melody-songs"
			spellcheck="false"
			autocomplete="off"
		/></label>
		{#if Object.keys(works).length}
			<div class="collections" aria-label="Collections" role="group">
				{#each ['', 'ASAP23', 'PC50', 'Melody'] as name (name)}
					<button aria-pressed={name === corpus} onclick={() => { corpus = name; at = 0; }}>
						{name || 'All'}
					</button>
				{/each}
			</div>
		{/if}
		<ul class="songs" id="melody-songs" role="listbox" aria-label="Songs">
			{#each shown as name, i (name)}
				<li role="option" aria-selected={i === chosen}>
					<button class="song" class:chosen={i === chosen} class:current={name === current} onclick={() => onPick(name)} onpointermove={() => (at = i)} tabindex="-1">
						{title(name)}
					</button>
					{#if i === chosen && onDelete && !works[name]}
						<button class="trash" onclick={() => onDelete(name)} tabindex="-1" aria-label="Move {name.replaceAll('-', ' ')} to the Trash" title="Move to the Trash (⌘⌫)">
							<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M6 2h4M3 4h10M4.5 4l.7 9.2a1 1 0 0 0 1 .8h3.6a1 1 0 0 0 1-.8L11.5 4M6.8 6.5v5M9.2 6.5v5" /></svg>
						</button>
					{/if}
				</li>
			{:else}
				<li class="none">{songs.length ? 'No song matches' : 'No songs yet'}</li>
			{/each}
		</ul>
		{#if onAdd}<button class="add" onclick={onAdd}>Add a song <span>.mid, or drop one on the page</span></button>{/if}
		{#if Object.keys(works).length}<a class="credits" href={asset('credits.html')}>Data credits</a>{/if}
		<p class="hint">↑ ↓ to move · Enter to play{onDelete ? ' · ⌘⌫ to delete' : ''} · Esc to close</p>
	</div>
</div>

<style>
	.credits {
		display: block;
		margin: 8px 12px;
		color: inherit;
		text-align: center;
	}
	.collections {
		display: flex;
		gap: 6px;
		padding: 8px 12px;
	}
	.collections button {
		padding: 4px 9px;
		border: 1px solid rgb(255 255 255 / 26%);
		border-radius: 5px;
		color: inherit;
		background: transparent;
		font: inherit;
		cursor: pointer;
	}
	.collections button[aria-pressed='true'] {
		background: rgb(255 255 255 / 16%);
	}
</style>

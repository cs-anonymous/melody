import { copyFile, readdir, readFile, rm, stat, writeFile } from 'node:fs/promises';
import { join } from 'node:path';

const output = 'build/pages';
const recitals = join(output, 'recitals');
const songs = join(output, 'songs');
const catalog = JSON.parse(await readFile(join(recitals, 'index.json'), 'utf8'));
const asap = catalog.filter(({ corpus }) => corpus === 'ASAP23');
const pc50 = catalog.filter(({ corpus }) => corpus === 'PC50').sort((a, b) => a.id.localeCompare(b.id));
if (asap.length !== 23 || pc50.length !== 50) {
	throw new Error('Generate the complete ASAP23 and PC50 catalog before building the Pages edition.');
}

const selection = [...asap, ...pc50.slice(0, 25)];
const selected = new Set(selection.map(({ id }) => id));
for (const entry of await readdir(recitals, { withFileTypes: true })) {
	if (entry.isDirectory() && !selected.has(entry.name)) {
		await rm(join(recitals, entry.name), { recursive: true });
	}
}

for (const { id, performances } of selection) {
	const work = join(recitals, id);
	await stat(join(work, 'score.svg'));
	for (const performance of performances) {
		await stat(join(work, `${performance.id}.json`));
		await stat(join(work, `${performance.id}.mp3`));
	}
}

await writeFile(join(recitals, 'index.json'), JSON.stringify(selection));
for (const entry of await readdir(songs, { withFileTypes: true })) {
	if (entry.isDirectory()) await rm(join(songs, entry.name), { recursive: true });
}
await writeFile(join(songs, 'index.json'), '[]');
await writeFile(join(output, '.nojekyll'), '');
await copyFile('LICENSE', join(output, 'SOFTWARE-LICENSE.txt'));

let size = 0;
for (const entry of await readdir(output, { recursive: true, withFileTypes: true })) {
	if (entry.isFile()) size += (await stat(join(entry.parentPath, entry.name))).size;
}
if (size > 1_000_000_000) throw new Error(`GitHub Pages output exceeds 1 GB (${size} bytes).`);
console.log(`GitHub Pages: ${selection.length} works, ${(size / 1_000_000).toFixed(1)} MB in ${output}`);

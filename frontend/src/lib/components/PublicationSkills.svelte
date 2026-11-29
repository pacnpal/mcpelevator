<script lang="ts">
	import type { SkillChange } from '#lib/publication.js';

	let { skills }: { skills: SkillChange[] } = $props();
</script>

{#if skills.length}
	<section class="grid gap-3">
		<h3 class="text-sm font-medium">Skills</h3>
		{#each skills as skill (skill.name)}
			<details class="rounded border p-3">
				<summary>{skill.name} · {skill.change}</summary>
				<dl class="my-3 grid grid-cols-[auto_1fr] gap-x-3 text-sm">
					<dt>Package</dt><dd>{skill.origin}</dd>
					<dt>Grants</dt><dd>{skill.grants.join(', ')}</dd>
					{#if skill.tools.length}<dt>Tools</dt><dd>{skill.tools.join(', ')}</dd>{/if}
				</dl>
				{#each Object.entries(skill.previous_files) as [path, content] (path)}
					<h4 class="text-sm">Previous {path}</h4>
					<pre class="mb-2 whitespace-pre-wrap break-words text-sm">{content}</pre>
				{/each}
				{#each Object.entries(skill.files) as [path, content] (path)}
					<h4 class="text-sm">{path}</h4>
					<pre class="whitespace-pre-wrap break-words text-sm">{content}</pre>
				{/each}
			</details>
		{/each}
	</section>
{/if}

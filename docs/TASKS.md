# Task and adapter reference

## Add priorities and prerequisites to Markdown ideas

1. Keep your ideas in Markdown. Run `./crew ideas --project example --all` and copy the IDs for the ideas you want to configure.
2. Create `example.tasks.json` beside your local config. Replace the example IDs below with the IDs from `ideas`. Each project gets its own file.

   ```json
   {
     "version": 1,
     "tasks": {
       "0123456789abcdef": {"priority": 10, "depends_on": ["fedcba9876543210"]},
       "fedcba9876543210": {"priority": 2}
     }
   }
   ```

3. Add `"task_metadata": {"example": "example.tasks.json"}` as a top-level field in `config.local.json`. Relative paths start at the config directory. See the [JSON Schema](../task-metadata.schema.json) for the file format.
4. Run `./crew run --project example --max-tasks 2 --dry-run` to check the graph and preview the selection. `ideas` shows priorities and declared prerequisites. The run preview shows which tasks fit the limit and which selected prerequisites still need to run.

Larger integer priorities run first among eligible tasks. Ties use mentions and then recency. An omitted priority is `0`, and an omitted `depends_on` means the idea has no prerequisites. All IDs must come from the same project's idea feed. The native feed covers up to 100 ideas. A custom launcher must honor larger `--limit` values for full discovery.

Only a `complete` task satisfies a prerequisite. A previously completed idea can satisfy it in a new run. A reviewed idea that needs changes is skipped by default and leaves its dependents ineligible. `--repeat` allows reviewed ideas to run again and uses fresh prerequisite results. A task selected with `--idea` brings its unfinished prerequisites into scope. If the limit only fits those prerequisites, run the idea again after they complete. During parallel execution, a dependent becomes eligible after all prerequisites complete. Failed or paused work can be retried through `resume`.

Completion records a review approval. If the dependent needs the prerequisite's code changes, run the prerequisite separately and integrate its patch into the source before starting the dependent.

IDs depend on the project key and the whitespace-normalized idea text. After substantive edits or removal from the feed, update the file's keys and dependency references. If stale metadata prevents `ideas` from listing new IDs, temporarily remove that project's `task_metadata` entry and list them again. Removing the entry also restores Markdown-only scheduling for future runs. Saved runs resume from their own manifests, including runs created before task metadata was available.

## Provider adapter contract

`sleepycrew.providers` defines a versioned interface for text providers. Each adapter declares its supported roles and the tools it needs for each role in a `ProviderManifest`. Version 1 supports planning, research, and review. Planning and review require an empty tool list. Research may declare public search and fetch, and `bind_provider` requires the host to supply a handler for each declared tool.

Pass the bound runner to `execute_run` for the stages the host selects. The adapter receives the role, prompt, and time budget. Tool calls go through a callback that checks the role's declaration. Tool access ends when the adapter returns or the deadline passes. Host handlers enforce resource restrictions, such as which URLs a fetch handler may access.

Use this interface with trusted Python code only. The deadline cannot interrupt an in-process adapter or handler. The live CLI routes only to its built-in providers, and the adapter interface exposes no implementation role or workspace access. `tests/fake_provider.py` uses offline handlers to exercise the contract through the workflow runner.

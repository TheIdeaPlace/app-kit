# theideaplace-appkit

Shared pieces for The Idea Place's wxPython apps. Nothing in it imports wx, so each module can
be tested on its own and used from any app.

## Modules

- `difftext`: a diff as text to read a line at a time with a screen reader. Each line starts
  with its mark, in the style the person chooses: words ("Added:", "Removed:", "Unchanged:"),
  short words ("Add", "Del", "Same"), diff symbols ("+", "-", "="), or diff symbols with
  changed lines, where a removed line and the line that replaces it read "!- old", then
  "!+ new" (each change heard whole, so those pairs come out of the diff's order). Every
  style gives one line out for each line in. `parse_unified` reads `git diff` output and
  GitHub's `files[].patch`; not combined (`@@@`) or coloured diffs, so run git with
  `--no-color`. Used by The Chat Place's Changed Files (TheIdeaPlace/AIChat#174).

- `sounds`: short sounds from `sounds/` at the top of this repo, played one at a time with the
  flood rules in that folder's README. `SoundPlayer.play` returns at once, takes a priority
  (`AMBIENT`, `NORMAL` or `URGENT`), and no audio problem reaches the caller. `stop` is for Mute,
  and `preview` and `stop_preview` are for a settings screen. Windows uses `waveOut`, macOS
  `afplay`, and Linux `pw-play`, `paplay` or `aplay`, so it adds no dependency. Also here:
  `read_wav`, which checks a person's own file, `safe_file_name`, and `quiet_now`, for
  presentations and full-screen programs. Used by The Chat Place (TheIdeaPlace/AIChat#250).

- `soundschemes`: sound schemes and scheme files as `sounds/SCHEMES.md` sets them out. `catalog`
  gives an app's events from `apps.json`; `parse_ref`, `resolve` and `portable` handle a stored
  sound; `read_scheme_file` checks a file from anywhere and `write_scheme_file` makes one the same
  way every time; `install_sounds` puts an imported scheme's sounds in the app's folder.

- `soundgallery`: the sound gallery's signed list and checked downloads. `Gallery(app).schemes()`
  and `.download(entry)`, raising a `GalleryProblem` whose text can be shown. Checking the signature
  needs the `gallery` extra (`pycryptodomex`), or `cryptography`.

- `cli_agents`: running the `claude` and `codex` command-line tools on the person's own
  subscription. `find_claude` and `find_codex` return the native program, never a `.cmd`, `.bat`
  or `.ps1` shim or a Node script, and look in the Homebrew, npm and installer folders that an
  app started from the Finder or a desktop menu can't see. `claude_child_environment` and
  `codex_child_environment` drop the API keys, endpoints and host-session variables that would
  move billing off the subscription (the lists are constants). `check_claude_sign_in` and
  `check_codex_login` say how each is signed in, as plain data each app words itself, and
  `claude_uses_api_key` reads `apiKeySource` from Claude Code's `system/init` event.
  `ProcessTree` kills a child with everything it started: a Job Object on Windows, a process
  group elsewhere. From The Chat Place.

- `codex_app_server`: a small read-only client for `codex app-server --listen stdio://`.
  `check_account` reads the account and says whether it's ChatGPT with the default model
  provider; `list_models` gives every model with its display name, reasoning efforts, default,
  hidden flag and input types. Every request times out, and closing always ends the process
  tree. From The Chat Place.

- `ai.secrets`: secrets such as API keys in the system's own store. `SecretStore(app_name)` has
  `save(name, value)`, `load(name)`, `has(name)`, `delete(name)` and `available()`; a store that
  won't keep or forget something raises `SecretStoreError`, and an unreadable one loads as
  nothing. Windows uses Credential Manager, with the target `"<app name>/<name>"`, which is how
  Image Description Toolkit has always kept its keys. macOS uses the Keychain through the
  Security framework (service: the app name, account: the name). Linux uses the Secret Service
  through `secret-tool`. The secret is never on a command line or in a log. Also here:
  `migrate_dpapi_file(path)`, which reads one of The Chat Place's old DPAPI key files so it can
  move the key over, `scrub(text)`, which hides anything shaped like an Anthropic or OpenAI key,
  and `key_ending(key)`, its last four characters.

- `ai.keys`: a provider's API key, in Image Description Toolkit's order:
  `resolve_api_key(provider, store, extra_sources)` tries the environment variable
  (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `OLLAMA_API_KEY`), then the `SecretStore`, then each of
  the app's own sources (callables, given the provider's name, for a settings file or an old key
  file). `key_source` says which one it came from. Providers are `"anthropic"` (or `"claude"`),
  `"openai"` and `"ollama-cloud"` (or `"ollama.com"`); any other needs no key, which
  `requires_api_key` says. `looks_like_key(provider, text)` checks pasted text, and
  `save_api_key` and `delete_api_key` keep a key where `resolve_api_key` looks.

- `ai.prices`: what Claude and OpenAI models cost, from `ai/prices.json`, in US dollars per
  million tokens: input, cached input, output, and where the page has them a cache write rate,
  long-context rates and the date a price ends. `rates_for(model, as_of=None)` gives a `Price` of
  `Decimal`s, or None. It takes a model's aliases ("claude-haiku-4-5"), and prices a dated
  snapshot ("gpt-5-mini-2025-08-07") as its model unless `exact=True`.
  `estimate(model, input_tokens, output_tokens, cached_input_tokens=0)` gives dollars or raises
  `Unpriced`. `cost_words(amount)` says a cost in whole cents ("6 cents", "less than a cent"), or
  with `style=FIGURES` to two figures under ten cents ("2.1 cents"). `NO_PER_TOKEN_CHARGE` names
  the providers that don't charge by the token. The **Model prices** workflow compares the table
  with the pricing pages every Monday (`tools/check_model_prices.py`) and keeps an issue labelled
  `model-prices` open while they differ. A frozen app needs `prices.json` bundled: with
  PyInstaller, `--collect-data theideaplace_appkit`.

## Using it

Pin a tag or a commit of main in the app's `requirements.txt`:

```
theideaplace-appkit @ git+https://github.com/TheIdeaPlace/app-kit@python-v0.2.0#subdirectory=python
```

Import it at the top of a module the app always imports, so PyInstaller bundles it without a
`--hidden-import`.

## Releasing

Bump `version` in `pyproject.toml` and `__version__` in `theideaplace_appkit/__init__.py`
together, merge, then tag `python-v<version>`. Apps move to the new tag on their own schedule.

## Tests

```
python -m pytest python/tests
```

`ai.secrets`' round trip through the real store runs only with `APPKIT_REAL_SECRET_STORE=1`, as
CI sets it; on a Mac it can raise Keychain prompts.

## Test coverage

The **Coverage** workflow runs every Monday at 13:00 UTC (or by hand: Actions, Coverage, Run
workflow). It measures how much of `theideaplace_appkit` the tests run on Windows, macOS and Linux,
lines and branches, with Python 3.12, and combines the three (#41). The tests themselves aren't
measured. `tools/coverage_check.py` compares the result with `testing/coverage/baseline.json` and
flags:

- the whole package falling more than 1 point;
- a file of 50 statements or more falling more than 5 points;
- any file, a new one included, with 25 or more statements more that no test runs.

A drop files an issue labelled `coverage-regression`, or comments on the one already open. When a
new file is flagged, the report also names any file gone since the baseline, as the new one may
only have moved. Each run's summary page shows the report, and its `coverage-report` download has
`coverage.json` and the per-line HTML.

The baseline changes only when it's accepted, so a slow slide is still caught. When a drop is
expected (code moved, tests removed on purpose), or coverage rose and the bar should rise with it,
download `coverage.json` from a run's `coverage-report` and accept it in a pull request, from this
folder:

```
gh run download RUN_ID -n coverage-report -D cov
python tools/coverage_check.py cov/coverage.json --accept --measured "main at SHA, DATE, run RUN_ID"
```

To measure locally: `pip install pytest-cov`, then, from this folder,
`python -m pytest -q tests --cov --cov-report=term-missing` (`pyproject.toml` has the settings).
One platform alone reads lower than the combined figure, because each skips the others' tests.

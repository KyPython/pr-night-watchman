# Pilot tooling (spec section 12) - DRAFT, implementation stage, 2026-11-29

`replay.py` (subcommands `select`, `fixture`, `check-policy`, `run`, `aggregate`, `audit`) and `policy.json` (P03).
Contract: docstring of `tests/pilot/pilot_synth.py`. Standard library only; the product is run only as `python -m prnw`.

NOT DONE and not authorized: no replay on the real LamportLogic repository (P07), and the P03 confirmation run of each
check on the clean cut-off snapshot is outstanding. Until it is recorded, `json_parse` (JSONC files) and `py_ast` (syntax
newer than the image's Python) may fail on the clean snapshot; per P03 a failing check is then dropped from the policy.
Open choices for KyJahn: `limits` other than `diff_max_bytes` (200000, PROPOSED) are implementation choices.
Results go to a private directory under /Users/ky/pnw-pilot/ (outside every git work tree); `run` refuses otherwise.
`run` flags: `--authorization TEXT` is REQUIRED (who, when, cut-off, N; checked against the summary's banned wording before any
PR runs, recorded first in `rows.jsonl` and in `results.json`). `--baseline FILE` is optional ({check_id: exit} from recorded
clean-snapshot runs; enables FAILS_ON_BASE and is reported in the summary). `--source` must be an existing local directory:
URLs, `host:path` addresses and values starting with `-` are refused, and git receives it after `--`.
`run` refuses a results directory inside a work tree, a `.git` directory or a bare repository (symlinks resolved).
Octopus merges are excluded as OCTOPUS_MERGE and a repeated PR number as DUPLICATE_PR_NUMBER (the newer merge is replayed);
neither is replaced. A KNOWN `ci_result` needs a `source`. The policy lint also scans `sh -c`/`bash -c` strings for the
forbidden programs; it stays advisory.

## Policy 2 (spec 12.6, P09 to P19) - DRAFT, implementation stage, 2026-11-29

Files: `policy-node.json` (policy 2), `build_image.py` (image build, P10/P11), `node-image/run-check` (in-image wrapper, P12/P13),
and new `replay.py` options. Contract: docstring of `tests/pilot/p2_synth.py`. Policy 1 (`policy.json`, its lint, results) is unchanged.

NOT DONE and not authorized: the real LamportLogic image is not built, no replay was run, and the P14 clean-snapshot run of each
check is outstanding (a check that fails there is dropped and the drop recorded). `policy-node.json` holds a PLACEHOLDER image
(all-zero digest, name `prnw-node-pilot`): after the owner-authorized build, put the `image_ref` of the BUILT record into it,
then run `replay.py check-policy --policy pilot/policy-node.json --profile node --build-record RECORD`. The file's SHA-256 is then
what the authorization text must carry.

Commands: `build_image.py build ...` (exit 0 record, 1 build failed, 2 refusal with a token); `replay.py check-policy --profile node
--build-record F [--runtime-digest sha256:HEX]`; `fixture --reversed`; `aggregate --profile node`; `compare --policy1 F --policy2 F
--out D`; `pre-replay-report --mirror D --cutoff SHA --n N --policy F --build-record F --out F`; `run --profile node --build-record F
--pre-replay-report F` (refuses without the report and a full authorization). With `--profile node`, `run` also records one
baseline run per PR whose head run failed a check (reversed fixture, never retried, `pr-N/base-out`); `audit` verifies those traces too.

Choices the tests left open: the wrapper has a fourth tool, `run-check drift`, used by the `deps_drift` check (it runs only the guard,
so a tsc failure cannot be mistaken for drift). The wrapper falls back to `<pkg>/bin/<entry>` when `.bin/<tool>` is a package-manager
shell shim. Build default for the disk gate is 8 GiB free (`--min-free-bytes`). The install is `pnpm install --frozen-lockfile
--ignore-scripts --filter './packages/*'` as proposed; whether root dependencies are included is untested (UNKNOWN until the clean run).
`.npmrc` in the context is refused if it holds any `_auth*`/`_password` key or registry-scoped line.

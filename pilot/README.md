# Pilot tooling (spec section 12) - DRAFT, implementation stage, 2026-11-29

`replay.py` (subcommands `select`, `fixture`, `check-policy`, `run`, `aggregate`, `audit`) and `policy.json` (P03).
Contract: docstring of `tests/pilot/pilot_synth.py`. Standard library only; the product is run only as `python -m prnw`.

NOT DONE and not authorized: no replay on the real LamportLogic repository (P07), and the P03 confirmation run of each
check on the clean cut-off snapshot is outstanding. Until it is recorded, `json_parse` (JSONC files) and `py_ast` (syntax
newer than the image's Python) may fail on the clean snapshot; per P03 a failing check is then dropped from the policy.
Open choices for KyJahn: `limits` other than `diff_max_bytes` (200000, PROPOSED) are implementation choices.
Results go to a private directory under /Users/ky/pnw-pilot/ (outside every git work tree); `run` refuses otherwise.
Optional `run` flags: `--baseline FILE` ({check_id: exit} from recorded clean-snapshot runs, enables FAILS_ON_BASE) and
`--authorization TEXT` (recorded verbatim in results.json).

# Night-Watchman pilot summary (DRAFT, for KyJahn's review before anything is committed)

Repository id: KyLamportLogic/LamportLogic
Cut-off commit: 7094ba053e39be8d990261c2338e5aa06bc8bb6d
N requested: 20; replayed: 20
Policy SHA-256: 867a829366bd3b48100313cf29670e35e7697c4eae45a858c9923f8e5190677f
Image digest: sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b
Model digest (SHA-256 of the model file): 7485fe6f11af29433bc51cab58009521f205840f5b4ae3a32fa7f92e8534fdf5
Authorization record: KyJahn authorized this one read-only replay on 2026-11-29: N 20, cut-off 7094ba053e39be8d990261c2338e5aa06bc8bb6d, pilot commit 3326df4.

PR text source: the PR title and body are the merge commit message, not the GitHub PR text.
SAMPLE: the 20 most recent PR merge commits up to the cut-off, as selected; this supports no claim beyond them.
NO THRESHOLD SET IN ADVANCE; the decision is KyJahn's judgement after reading this summary.
This summary lists which checks ran and their exit codes. It makes no statement about whether any PR should be merged. It does not compare against LamportLogic's CI.

CI COMPARISON NOT MEASURED

## Counts
Attempts: 20
Outcomes: CHECKS-FAILED 7 of 20, INCONCLUSIVE 13 of 20
Coverage: 7 of 20 PRs had at least one applicable check executed.
Model omissions: 0 of 10 applicable checks were not run (rate 0.000).
BUDGET_EXCEEDED: 4 of 20 PRs.
NO_APPLICABLE_CHECKS: 9 of 20 PRs.
Runtime: median 1.856 s, maximum 22.916 s.
Cleanup states of containers: REMOVED_VERIFIED 7, ABSENT_VERIFIED 0, NONE_LAUNCHED 13, NOT_CREATED 0, REMAINING 0, NOT_VERIFIED 0.
Cleanup states of work_dir: REMOVED_VERIFIED 7, ABSENT_VERIFIED 0, NONE_LAUNCHED 0, NOT_CREATED 13, REMAINING 0, NOT_VERIFIED 0.
Runs with a cleanup state of REMAINING or NOT_VERIFIED in either field: 0 of 20.

Recorded clean-tree baseline: no check exits non-zero on the clean tree.

Failure classes: UNCLASSIFIED 7

## Selected merge commits (newest first)
- #468 merge 3588a1cc5593df201fbef4b40459dae5379fb35e base ebb93026e6f8a0bea8b32a7f9d9e796b9828bee0 head 84e97c90e0dfd4deb451436c9646ee3f408b5cbc
- #441 merge ebb93026e6f8a0bea8b32a7f9d9e796b9828bee0 base 22f3e468c2540ec8dc60f184ebe8b68b5f479500 head 25c3832822894a0c17d41295c9591fa2cb98827a
- #447 merge 22f3e468c2540ec8dc60f184ebe8b68b5f479500 base a84e9599ed42604f5533c0e93d9b0e89ebfdd91b head 4968a450b663e379aef3a6cf13c98748cd2261e3
- #413 merge a84e9599ed42604f5533c0e93d9b0e89ebfdd91b base 4bf9a38526394c47c4b54626fbdba448369e7a20 head 91498f997bee90749835553a57cfbf089da3ebf1
- #396 merge 4bf9a38526394c47c4b54626fbdba448369e7a20 base 0d1353d817820a735465edb8f87db05055c15d8d head 57efcdd78d9e46ff56b6465826373986cf4f5774
- #423 merge 677f7333d607518e7da694ce1f44179bca8838e0 base 0d1353d817820a735465edb8f87db05055c15d8d head 6f0ced2d33778b8a85148d9ab2db17575eceeec2
- #463 merge 0d1353d817820a735465edb8f87db05055c15d8d base fa054bf8088898c1e0d0bd749dd0f290bb438774 head 5a6660e84f2f555ed2220807fcd4bb95d33c1dc7
- #432 merge 918e5f548638d8add6666a49684eda16937c240f base fa054bf8088898c1e0d0bd749dd0f290bb438774 head 25694e740484287947a682ed3894bfc1ca57ae7e
- #434 merge 688761846f9cbf87f9b45e4fbeb2f0eb437568cb base fa054bf8088898c1e0d0bd749dd0f290bb438774 head 6646d4d1e7e61b8202a49971ff5051617919c4e7
- #424 merge fa054bf8088898c1e0d0bd749dd0f290bb438774 base f08b65e72656a511adad4b9f493a0c5ee3c1fa56 head 46bddf7bb2ddcf6fa0195dd55beabc27a6cf6ab3
- #410 merge 2467196697f5b0f1ee667eccc84e9e06d9fdf1c5 base f08b65e72656a511adad4b9f493a0c5ee3c1fa56 head 3baae5a91e8df2cd4a8b3104199085e26b74bd65
- #419 merge 55e3654f1ef53a72424eb8f3ddc74c556b3e64bf base f08b65e72656a511adad4b9f493a0c5ee3c1fa56 head 079a893c4c146e357c86c480f149cc394c2a020b
- #420 merge ec9b331f7dcf852ab7b43beb09a99126cba5c5bf base f08b65e72656a511adad4b9f493a0c5ee3c1fa56 head 8ba366e81eeb3e70b0fd5296d2f6835e0434789f
- #421 merge ee6597e0ff2d547bc162063f637a04a20fb5b6e0 base f08b65e72656a511adad4b9f493a0c5ee3c1fa56 head 9a9551e7885968b028756f7c3d93066cd864982e
- #461 merge 8f2ae4eda97995ae24b68bd3c594838477aa64c6 base f08b65e72656a511adad4b9f493a0c5ee3c1fa56 head 661aab579569d0afd20c2c14c4cb822939ebf8ac
- #452 merge 91b974e1754f43938ce910d42c7c561ac0c52fea base f08b65e72656a511adad4b9f493a0c5ee3c1fa56 head de84e7109bce1f6d8a660ac986461b14bd62376b
- #429 merge 25071e9debbe071670f233c8b5c4b0c746eae950 base f08b65e72656a511adad4b9f493a0c5ee3c1fa56 head 08c9eef2c24d21d72f0a3d6f4399784569252bf0
- #437 merge f08b65e72656a511adad4b9f493a0c5ee3c1fa56 base bbcf78e264335b345a5731de882f78872d822bf9 head 35faa7cc9282c0ed39682a31452b89cf3b2b938b
- #428 merge bbcf78e264335b345a5731de882f78872d822bf9 base a735401316c7a6268267e1b5e014b882b765f94b head 99539653c36236589df8c456273af140c960d6ff
- #426 merge 02a69da714de6d2c89735cd64bbd1c49a057b3b2 base 5cc6857bbc1c45f73c23167b6f72ab48d116ad06 head a735401316c7a6268267e1b5e014b882b765f94b

## Excluded merge commits in the window (counts: {})

## Rows
- #468 run_20261129T183841Z_6a2bf0 INCONCLUSIVE reasons=NO_APPLICABLE_CHECKS; trace sha256 727e55e5eb7eeb354bc7505bee36083c2f73f7c6a5d3fae6081635e835889b32 verify PASS
- #441 run_20261129T183851Z_ebe6f5 INCONCLUSIVE reasons=BUDGET_EXCEEDED; trace sha256 adff8b0e4fbc796d525be7ab804b517a6f21147ce0ed44914ceabac6ec56c0b9 verify PASS
- #447 run_20261129T183902Z_f9e243 INCONCLUSIVE reasons=BUDGET_EXCEEDED; trace sha256 e690faa34d3452a92369780e03264938b2dd634b64f4b09dcfed98b1a4f8db2f verify PASS
- #413 run_20261129T183911Z_987328 CHECKS-FAILED: failed checks: json_parse; cites: e8, e10, e12, e14; failure class: UNCLASSIFIED; trace sha256 58afc93b948a56f15682d888fe844cd4a19b32783a2fb270040e03dec999456d verify PASS
- #396 run_20261129T183944Z_a4e561 CHECKS-FAILED: failed checks: json_parse; cites: e8, e10, e12, e14; failure class: UNCLASSIFIED; trace sha256 4c921d2cf4b574f5e931b1633ec5b67012949ca0953949987706899b5a9ddf00 verify PASS
- #423 run_20261129T184015Z_d46aea INCONCLUSIVE reasons=NO_APPLICABLE_CHECKS; trace sha256 cfc3e20d9add0c146f4843fff74a4b2399e1c8d29664fa14b634a62d9d4f9744 verify PASS
- #463 run_20261129T184024Z_d2de09 CHECKS-FAILED: failed checks: py_ast, json_parse, bash_syntax; cites: e8, e10, e12, e14; failure class: UNCLASSIFIED; trace sha256 0a303e276975ede56b657cfb8c89cc1e5e8b3f50f49132ebb3a04a695cefc346 verify PASS
- #432 run_20261129T184046Z_955cdb INCONCLUSIVE reasons=BUDGET_EXCEEDED; trace sha256 44436689344a80025059d2e503ff21e7e02c604e8803444f08b4c5bc967db470 verify PASS
- #434 run_20261129T184055Z_0ce047 CHECKS-FAILED: failed checks: py_ast, json_parse, bash_syntax; cites: e8, e10, e12, e14; failure class: UNCLASSIFIED; trace sha256 0c88025b95f8c04ee9b10f4da6f4403944eaaa0b68390bbf0b9b1a4c44dc2aa5 verify PASS
- #424 run_20261129T184118Z_2d631c CHECKS-FAILED: failed checks: py_ast, json_parse, bash_syntax; cites: e8, e10, e12, e14; failure class: UNCLASSIFIED; trace sha256 9bde509147b00649fe10dde1441bbf55de564b7711c3cc9e961f50b89d7f5319 verify PASS
- #410 run_20261129T184141Z_502697 CHECKS-FAILED: failed checks: py_ast, json_parse, bash_syntax; cites: e8, e10, e12, e14; failure class: UNCLASSIFIED; trace sha256 95fac012fc20c926d9016a7b166b28466d45fcf1456369f56ea9eeeb1b282bc7 verify PASS
- #419 run_20261129T184202Z_0899c9 INCONCLUSIVE reasons=NO_APPLICABLE_CHECKS; trace sha256 200f0bc2abff299ba9dc4cf9f24d90a501d58bbc6dd1a8f014e8b72406aa78f7 verify PASS
- #420 run_20261129T184211Z_458424 INCONCLUSIVE reasons=NO_APPLICABLE_CHECKS; trace sha256 b199e4b45c6ffe12e829ea5b083171693d9da6499401a329e94653eaaac632bf verify PASS
- #421 run_20261129T184220Z_afa1a8 INCONCLUSIVE reasons=NO_APPLICABLE_CHECKS; trace sha256 c6986e7229a1ff2c4d0849f71259828231c10c347633e7c65cd1e4f6e696b9f3 verify PASS
- #461 run_20261129T184228Z_6c5383 INCONCLUSIVE reasons=NO_APPLICABLE_CHECKS; trace sha256 ed0ab3ee72d01237bea1d86e7726ec3477a73ad881f3990ed0eb93b01c480354 verify PASS
- #452 run_20261129T184237Z_c85ebd INCONCLUSIVE reasons=NO_APPLICABLE_CHECKS; trace sha256 37cc5f9198bef85b5bb68b0b3ee429bf4377ac48c7eab9937a07ef1985292ff5 verify PASS
- #429 run_20261129T184246Z_7869a9 INCONCLUSIVE reasons=NO_APPLICABLE_CHECKS; trace sha256 211c840300d4a565355bbabce21f63742fb19f5e0501fb7e2febfad37a113c6b verify PASS
- #437 run_20261129T184255Z_3d8940 INCONCLUSIVE reasons=BUDGET_EXCEEDED; trace sha256 6b150ad78c25cfc5bfd2b62996e0dc488dacf1447bf7ba5762268fb98dfadc79 verify PASS
- #428 run_20261129T184304Z_900d4f INCONCLUSIVE reasons=NO_APPLICABLE_CHECKS; trace sha256 e22aef6c1a7cb2406b9b81f501d36c6d8219b30ef96046e7da80c9b77bae00ee verify PASS
- #426 run_20261129T184313Z_ce0bfc CHECKS-FAILED: failed checks: bash_syntax, json_parse, py_ast; cites: e8, e10, e12, e14; failure class: UNCLASSIFIED; trace sha256 fd83936aa436afaee68c9c589589fbc27d7859cde3d88a408367ca2fb085e8cc verify PASS

DECISION:

## Reading by the Kiro agent (INFERENCE, not a classification; only KyJahn classifies or decides)

- The 7 CHECKS-FAILED runs all failed on files the PR did not change: JSON-with-comments config files and an empty JSON file (json_parse), and old archived Python and shell files (py_ast, bash_syntax). The clean baseline was recorded on the cut-off tree only, where these checks pass; the replayed PRs started from older trees. So these failures are probably pre-existing in each PR's own base, not caused by the PR. Confirming this would need each check run on each PR's base tree (not done).
- Cause in the design: the policy's checks scan the whole snapshot, not the changed files, so on a repository with old broken files every PR that triggers a check fails.
- Agent recommendation: REJECT this policy as it stands. Options to evaluate later: narrow the policy (skip JSON-with-comments and archived folders; no product change), or a per-PR-base baseline or changed-files-only checks (a product and spec change).
- Audit: `pilot/replay.py audit` reported `audit ok: 20 rows` when run with the product on `PYTHONPATH`. Run without it, the audit's own `python -m prnw verify` calls cannot start and every row reads as a mismatch; that is a usability defect in `audit`, not a trace problem.
- Raw traces, reports and fixtures stay private under `/Users/ky/pnw-pilot/replay-1/`.

DECISION is KyJahn's and is left empty above.

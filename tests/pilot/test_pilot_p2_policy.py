"""Test stage, Kiro test-stage session, 2026-11-29, DRAFT. P09 (separation), P14 (applicability), P15 (policy-2 lint), P17 (limits).

Contract: p2_synth.py (`pilot/policy-node.json`, `check-policy --profile node`). Applicability is checked through the product's
own matcher (`prnw.policy.applicable_ids`), the same code the product uses on a real PR.
The clean-snapshot run of each candidate (P14 acceptance, first part) and the OOM and TIMEOUT behaviour under the P17 limits
need the real LamportLogic tree and the real image; they are not testable here (stage report).
"""
import copy
import json
import re

import pytest

import pilot_synth as ps
import p2_synth as p2
from prnw import policy as product_policy

WRAPPER = p2.WRAPPER_PATH


def load_node_policy():
    p2.require_file(p2.POLICY_NODE, "the policy-2 file")
    return json.loads(p2.POLICY_NODE.read_text(encoding="utf-8"))


def product_policy_of_file():
    pol, sha, err = product_policy.load(p2.POLICY_NODE)
    assert pol is not None, "the product loader rejects policy-node.json: %s" % err
    return pol


# ---------------------------------------------------------------- P09 separation
def test_p09_policy_2_is_a_separate_file_and_policy_1_is_byte_identical_to_the_spec_commit():
    p2.require_file(p2.POLICY_NODE, "the policy-2 file")
    assert p2.POLICY_NODE.resolve() != ps.PILOT_POLICY.resolve()
    assert p2.POLICY_NODE.read_bytes() != ps.PILOT_POLICY.read_bytes()
    for rel in ("pilot/policy.json", "docs/evidence/pilot-lamportlogic-replay-1.md", "tests/pilot/test_pilot_p03_policy.py",
                "tests/pilot/test_pilot_review11.py", "tests/pilot/pilot_synth.py"):
        want = p2.git_show("%s:%s" % (p2.SPEC_COMMIT, rel))
        assert want is not None, "FIXTURE BUG: %s is not in %s" % (rel, p2.SPEC_COMMIT)
        got = (p2.REPO / rel).read_bytes()
        assert got == want, "%s differs from the spec commit %s: policy 1 and its tests must stay unchanged (P09)" % (rel, p2.SPEC_COMMIT)


def test_p09_the_policy_1_lint_without_a_profile_rejects_the_policy_2_file(env):
    p2.require_file(p2.POLICY_NODE, "the policy-2 file")
    cp = p2.p2_pilot("check-policy", "--policy", p2.POLICY_NODE, env=env)
    assert cp.returncode == 2 and "IMAGE_NOT_PYTHON" in p2.text(cp), "policy 1's lint must be unchanged: %s" % ps.tail(cp)
    cp1 = p2.p2_pilot("check-policy", "--policy", ps.PILOT_POLICY, env=env)
    assert cp1.returncode == 0, ps.tail(cp1)


# ---------------------------------------------------------------- policy-2 file shape (P10, P14, P17)
def test_p14_the_policy_2_file_loads_in_the_product_and_names_only_candidate_checks():
    load_node_policy()
    pol = product_policy_of_file()
    ids = {c["id"] for c in pol["checks"]}
    assert ids <= p2.CANDIDATES, "checks outside the candidate list: %r" % sorted(ids - p2.CANDIDATES)
    assert "deps_drift" in ids, "deps_drift is required (P12)"
    assert ids - {"deps_drift"}, "at least one tool or gate check must survive its clean-snapshot run"
    assert all(c["kind"] == "verification" for c in pol["checks"])


def test_p17_limits_in_the_file_are_the_frozen_values_and_check_timeouts_are_300():
    pol = load_node_policy()
    assert pol["limits"] == p2.P2_LIMITS
    assert all(c["timeout_s"] == 300 for c in pol["checks"])


def test_p10_the_image_is_a_digest_reference_to_a_node_image_not_python():
    img = load_node_policy()["image"]
    assert re.fullmatch(r"[a-z0-9][a-z0-9._/\-]*@sha256:[0-9a-f]{64}", img), img
    assert not img.startswith("python@")


def test_p14_gate_checks_run_node_directly_and_package_checks_use_the_wrapper_with_fixed_arguments():
    pol = load_node_policy()
    for c in pol["checks"]:
        a = c["argv"]
        assert a[0] in ("node", WRAPPER), "%s: argv[0] %r" % (c["id"], a[0])
        assert not any(x in ("sh", "bash", "-c") for x in a), "%s uses a shell string" % c["id"]
        if c["id"].startswith("gate_"):
            assert a[0] == "node", "gate checks run node directly on /work, without the wrapper"
        elif c["id"] != "deps_drift":
            assert a[0] == WRAPPER and a[1] in ("tsc", "eslint", "jest")
            pkg = a[2]
            assert re.fullmatch(r"packages/[a-z0-9-]+", pkg), pkg
            assert c["applies_when"] == [pkg + "/**"], "%s must apply only to its package: %r" % (c["id"], c["applies_when"])
            assert c["env"].get("HOME") == "/tmp" and "--max-old-space-size=384" in c["env"].get("NODE_OPTIONS", ""), c["env"]
            if a[1] == "jest":
                assert "--runInBand" in a


def test_p14_no_check_applies_to_the_whole_tree():
    for c in load_node_policy()["checks"]:
        for g in c["applies_when"]:
            assert g not in ("**", "**/*", "*", "**/*.*"), "%s applies to the whole tree: %s" % (c["id"], g)


# ---------------------------------------------------------------- P14 applicability through the product matcher
def applicable(paths):
    return set(product_policy.applicable_ids(product_policy_of_file(), paths))


def present(*ids):
    have = {c["id"] for c in load_node_policy()["checks"]}
    return set(ids) & have


def test_p14_a_docs_only_change_has_no_applicable_check():
    load_node_policy()
    assert applicable(["docs/guide.md", "README.md"]) == set(), "a docs-only PR must end NO_APPLICABLE_CHECKS"


@pytest.mark.parametrize("path,expected", [
    ("packages/auth/src/index.ts", ("tsc_auth",)),
    ("packages/security/src/a.ts", ("tsc_security", "jest_security")),
    ("packages/billing/src/a.ts", ("tsc_billing", "eslint_billing", "jest_billing")),
    ("scripts/validate-ai-monetization-gate.js", ("gate_validate", "gate_unit")),
    ("scripts/__tests__/ai-monetization-gate.test.js", ("gate_validate", "gate_unit")),
])
def test_p14_a_change_selects_only_the_checks_of_what_it_touched(path, expected):
    load_node_policy()
    assert applicable([path]) == present(*expected), "wrong applicable set for %s: %r" % (path, sorted(applicable([path])))


@pytest.mark.parametrize("path", ["pnpm-lock.yaml", "pnpm-workspace.yaml", "package.json", "packages/auth/package.json",
                                  "packages/other/package.json"])
def test_p14_a_lockfile_or_manifest_change_selects_deps_drift(path):
    load_node_policy()
    assert "deps_drift" in applicable([path])


def test_p14_a_package_directory_prefix_is_not_a_package_match():
    load_node_policy()
    assert applicable(["packages/authx/src/a.ts", "packages/auth-extra/a.ts"]) == set()


def test_p14_two_packages_select_the_union_and_nothing_else():
    load_node_policy()
    got = applicable(["packages/auth/a.ts", "packages/billing/b.ts"])
    assert got == present("tsc_auth", "tsc_billing", "eslint_billing", "jest_billing")


# ---------------------------------------------------------------- P15 lint (table driven)
class Lint:
    def __init__(self, scratch, env):
        self.scratch, self.env = scratch, env
        self.synth = p2.node_repo(scratch / "src")
        self.record = p2.make_record(self.synth, self.synth.rev("HEAD"))
        self.record_path = p2.write_json(scratch / "record.json", self.record)

    def run(self, policy, runtime=None, profile=True):
        f = p2.write_json(self.scratch / "p2.json", policy)
        args = ["check-policy", "--policy", f, "--repo-id", ps.TEST_REPO_ID]
        if profile:
            args += ["--profile", "node", "--build-record", self.record_path, "--runtime-digest", runtime or p2.GOOD_DIGEST]
        return p2.p2_pilot(*args, env=self.env)

    def good(self):
        return p2.make_policy2(self.record)


@pytest.fixture
def lint(scratch, env):
    return Lint(scratch, env)


def mutate(policy, fn):
    p = copy.deepcopy(policy)
    fn(p)
    return p


def test_p15_the_clean_policy_2_is_accepted(lint):
    cp = lint.run(lint.good())
    assert cp.returncode == 0, ps.tail(cp)


@pytest.mark.parametrize("name,fn", [
    ("node with a baked tool path", lambda p: p["checks"][0].update(argv=["node", "/opt/repo/node_modules/.bin/tsc", "--noEmit"])),
    ("node with a tmp path", lambda p: p["checks"][0].update(argv=["node", "/tmp/w/x.js"])),
    ("node with a baked package path", lambda p: p["checks"][0].update(argv=["node", "/opt/repo/node_modules/typescript/bin/tsc"])),
    ("the wrapper itself", lambda p: p["checks"][0].update(argv=[WRAPPER, "jest", "packages/billing", "--runInBand"])),
])
def test_p15_policy_2_accepts_node_from_the_baked_path_and_the_wrapper(name, fn, lint):
    cp = lint.run(mutate(lint.good(), fn))
    assert cp.returncode == 0, "%s should be accepted. %s" % (name, ps.tail(cp))


@pytest.mark.parametrize("argv0", ["git", "pnpm", "npm", "npx", "yarn", "curl", "wget", "ssh", "gh", "sh", "bash", "python"])
def test_p15_policy_2_rejects_every_program_other_than_node_and_the_wrapper(argv0, lint):
    cp = lint.run(mutate(lint.good(), lambda p: p["checks"][0].update(argv=[argv0, "x"])))
    assert cp.returncode == 2 and "FORBIDDEN_ARGV" in p2.text(cp), "%s: %s" % (argv0, ps.tail(cp))


@pytest.mark.parametrize("name,argv", [
    ("shell string", ["sh", "-c", "node x.js"]),
    ("install through node", ["node", "/opt/repo/node_modules/.bin/pnpm", "install"]),
    ("npm install", ["npm", "install"]),
    ("pnpm install", ["pnpm", "install", "--frozen-lockfile"]),
    ("npx", ["npx", "tsc"]),
    ("etc passwd", ["node", "/etc/passwd"]),
    ("traversal out of opt", ["node", "/opt/repo/node_modules/../../etc/passwd"]),
    ("other opt path", ["node", "/opt/other/x.js"]),
    ("root path", ["node", "/x.js"]),
    ("another wrapper path", ["/opt/prnw/other", "tsc", "packages/auth"]),
    ("git inside node args", ["node", "x.js", "git"]),
])
def test_p15_policy_2_rejects_installs_network_tools_and_paths_outside_the_allowed_set(name, argv, lint):
    cp = lint.run(mutate(lint.good(), lambda p: p["checks"][0].update(argv=argv)))
    assert cp.returncode == 2 and "FORBIDDEN_ARGV" in p2.text(cp), "%s: %s" % (name, ps.tail(cp))


@pytest.mark.parametrize("name,fn,token", [
    ("python image", lambda p: p.update(image=ps.make_policy()["image"]), "IMAGE_NAME_MISMATCH"),
    ("another image name", lambda p: p.update(image="other@" + p2.GOOD_DIGEST), "IMAGE_NAME_MISMATCH"),
    ("wrong digest", lambda p: p.update(image=p2.RECORD_NAME + "@sha256:" + "e" * 64), "IMAGE_DIGEST_MISMATCH"),
    ("tag only image", lambda p: p.update(image=p2.RECORD_NAME + ":latest"), "IMAGE_NOT_PINNED"),
    ("short digest", lambda p: p.update(image=p2.RECORD_NAME + "@sha256:abc"), "IMAGE_NOT_PINNED"),
    ("supplied evidence", lambda p: p["checks"][0].update(kind="supplied_evidence"), "SUPPLIED_EVIDENCE_FORBIDDEN"),
    ("unlisted repo id", lambda p: p["allowed_repo_ids"].append("someone/else"), "REPO_ID_NOT_ALLOWED"),
    ("other repo id", lambda p: p.update(allowed_repo_ids=["someone/else"]), "REPO_ID_NOT_ALLOWED"),
    ("memory", lambda p: p["limits"].update(memory="512m"), "LIMIT_MISMATCH"),
    ("pids", lambda p: p["limits"].update(pids=128), "LIMIT_MISMATCH"),
    ("tmpfs", lambda p: p["limits"].update(tmpfs_size="64m"), "LIMIT_MISMATCH"),
    ("tool calls", lambda p: p["limits"].update(max_tool_calls=4), "LIMIT_MISMATCH"),
    ("diff max", lambda p: p["limits"].update(diff_max_bytes=400000), "LIMIT_MISMATCH"),
    ("step timeout", lambda p: p["limits"].update(step_timeout_s=120), "LIMIT_MISMATCH"),
])
def test_p15_policy_2_rejects(name, fn, token, lint):
    cp = lint.run(mutate(lint.good(), fn))
    assert cp.returncode == 2 and token in p2.text(cp), "%s: expected %s. %s" % (name, token, ps.tail(cp))


def test_p15_the_image_must_equal_the_digest_the_runtime_holds(lint):
    cp = lint.run(lint.good(), runtime="sha256:" + "f" * 64)
    assert cp.returncode == 2 and "IMAGE_RUNTIME_MISMATCH" in p2.text(cp), ps.tail(cp)


def test_p15_a_policy_with_no_profile_flag_still_uses_the_policy_1_rules(lint):
    assert lint.run(lint.good()).returncode == 0, "control: the same policy is accepted by the node profile"
    cp = lint.run(lint.good(), profile=False)
    assert cp.returncode == 2 and "IMAGE_NOT_PYTHON" in p2.text(cp), ps.tail(cp)

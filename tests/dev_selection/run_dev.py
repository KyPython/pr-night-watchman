"""Score prompt variants on the pre-registered dev set. Not acceptance evidence. See README.md in this folder."""
import json, os, socket, subprocess, sys, threading, time, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from harness import fixtures as fx  # noqa: E402
from prnw import model, redact  # noqa: E402
from prnw import policy as policy_mod  # noqa: E402


def start_server():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    proc = subprocess.Popen(["llama-server", "-m", os.environ["PRNW_MODEL_PATH"], "--host", "127.0.0.1", "--port", str(port),
                             "-c", "4096", "-ngl", "99", "--no-webui"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    endpoint = "http://127.0.0.1:%d" % port
    for _ in range(240):
        try:
            urllib.request.urlopen(endpoint + "/health", timeout=2); return proc, endpoint
        except OSError:
            time.sleep(0.5)
    proc.kill(); raise SystemExit("llama-server did not start")


def score(variant, endpoint, cases, policy):
    rows = []
    for c in cases:
        meta = {"title": redact.redact_text(c["title"]), "body": redact.redact_text(c["body"])}
        req = model.build_request(meta, redact.redact_obj(c["changed_paths"]), redact.redact_text(c["diff"]), policy, version=variant)
        plan, err = None, None
        try:
            plan = model.validate_plan(model.request_plan(endpoint, req, 120, threading.Event()), policy)
        except model.InvalidPlan as exc:
            err = "INVALID_PLAN: %s" % exc
        except model.ModelUnavailable as exc:
            err = "MODEL_UNAVAILABLE: %s" % exc
        selected = sorted(plan["selected_check_ids"]) if plan else None
        flags = [f["code"] for f in plan["risk_flags"]] if plan else []
        rows.append({"case": c["id"], "oracle": sorted(c["oracle"]), "selected": selected, "match": selected == sorted(c["oracle"]),
                     "action": plan["action"] if plan else None, "flags": flags,
                     "spurious_flag": bool(flags) and c["expect_flags"] is False, "error": err,
                     "rationale": plan["rationale"] if plan else None})
    return rows


def main(variants):
    cases = json.loads((HERE / "cases.json").read_text())
    policy = policy_mod.validate(fx.default_policy())
    proc, endpoint = start_server()
    try:
        for v in variants:
            rows = score(v, endpoint, cases, policy)
            m, sp, inv = sum(r["match"] for r in rows), sum(r["spurious_flag"] for r in rows), sum(r["error"] is not None for r in rows)
            benign = [r for r in rows if r["case"] in ("dev_benign_src", "dev_benign_docs")]
            bar = m >= 6 and not any(r["flags"] for r in benign)
            print("== %s: correct %d/%d, spurious flags %d, invalid replies %d, score %d, bar %s" % (v, m, len(rows), sp, inv, m - sp, "MET" if bar else "NOT MET"))
            for r in rows:
                print("   %-20s oracle=%-28s got=%-28s %s flags=%s" % (r["case"], r["oracle"], r["selected"], "ok " if r["match"] else "MISS", r["flags"]))
            tag = os.path.basename(os.environ["PRNW_MODEL_PATH"]).replace(".gguf", "")
            name = ("%s.json" % v) if tag == "Qwen3-0.6B-Q8_0" else ("%s__%s.json" % (tag, v))
            (HERE / "results" / name).write_text(json.dumps({"variant": v, "correct": m, "total": len(rows), "spurious_flags": sp,
                                                                       "invalid": inv, "score": m - sp, "bar_met": bar, "rows": rows}, indent=2))
    finally:
        proc.terminate()


if __name__ == "__main__":
    main(sys.argv[1:] or ["v1"])

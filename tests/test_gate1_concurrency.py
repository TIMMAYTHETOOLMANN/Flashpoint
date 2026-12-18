#!/usr/bin/env python3
"""
test_gate1_concurrency.py — Gate 1 Concurrent Concurrency Stress Test.

Spawns 20 concurrent workers (10 Python workers + 10 Node.js workers) executing
rapid concurrent transactions against the same SQLite WAL database.
Asserts:
  - Zero SQLITE_BUSY or SQLITE_BUSY_SNAPSHOT errors.
  - Complete data integrity and correct final row counts.
"""
import concurrent.futures
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from db_state import FlashpointDB

def run_python_worker(worker_id: int, db_path: str, iterations: int = 15) -> Dict[str, Any]:
    db = FlashpointDB(Path(db_path))
    written = 0
    errors = []
    for i in range(iterations):
        jid = f"py_job_{worker_id}_{i}_{time.time_ns()}"
        try:
            db.upsert_job({
                "job_id": jid,
                "source_key": "concurrency_test",
                "ats": "test_ats",
                "company": f"TestCo_{worker_id}",
                "title": f"Engineer_{worker_id}_{i}",
                "url": f"https://example.com/job/{jid}",
                "fit_score": 85.0 + (i % 10),
            })
            db.add_notification(f"Worker {worker_id} iter {i}", "Py worker notification", job_id=jid)
            written += 1
            time.sleep(0.01)
        except Exception as exc:
            errors.append(str(exc))
    return {"worker_id": worker_id, "type": "python", "written": written, "errors": errors}

def run_node_worker(worker_id: int, db_path: str, iterations: int = 15) -> Dict[str, Any]:
    script = f"""
    import {{ getDatabase }} from "./jobagent/autonomy/db.mjs";
    const db = getDatabase({json.dumps(str(db_path))});
    let written = 0;
    const errors = [];
    for (let i = 0; i < {iterations}; i++) {{
      const jid = `node_job_{worker_id}_${{i}}_${{Date.now()}}_${{Math.random().toString(36).slice(2, 6)}}`;
      try {{
        db.upsertJob({{
          jobId: jid,
          sourceKey: "concurrency_test",
          ats: "test_ats",
          company: "NodeCo_{worker_id}",
          title: `NodeDev_{worker_id}_${{i}}`,
          url: `https://example.com/node/${{jid}}`,
          fitScore: 90.0,
        }});
        db.addNotification(`Node worker {worker_id} iter ${{i}}`, "Node worker notification", "info", "system", jid);
        written++;
      }} catch (err) {{
        errors.push(err.message);
      }}
    }}
    db.close();
    console.log(JSON.stringify({{ worker_id: {worker_id}, type: "node", written, errors }}));
    """
    res = subprocess.run(["node", "--input-type=module", "-e", script], cwd=str(ROOT), capture_output=True, text=True)
    if res.returncode != 0:
        return {"worker_id": worker_id, "type": "node", "written": 0, "errors": [res.stderr.strip()]}
    try:
        return json.loads(res.stdout.strip().splitlines()[-1])
    except Exception as exc:
        return {"worker_id": worker_id, "type": "node", "written": 0, "errors": [f"Parse stdout error: {res.stdout} - {exc}"]}

def main():
    print("[gate1] Running Gate 1 verification suite...")

    # 1. Run db_state self-test
    res_db = subprocess.run([sys.executable, "tools/db_state.py", "--self-test"], cwd=str(ROOT), capture_output=True, text=True)
    assert res_db.returncode == 0, f"db_state.py self-test failed: {res_db.stderr}"
    print("[gate1] db_state.py --self-test: PASS")

    # 2. Run vault_dpapi self-test
    res_vault = subprocess.run([sys.executable, "tools/vault_dpapi.py", "--self-test"], cwd=str(ROOT), capture_output=True, text=True)
    assert res_vault.returncode == 0, f"vault_dpapi.py self-test failed: {res_vault.stderr}"
    print("[gate1] vault_dpapi.py --self-test: PASS")

    # 3. 20-worker concurrent Node / Python write test
    test_db_path = ROOT / "jobagent" / "state" / "_gate1_stress_test.db"
    for p in [test_db_path, Path(str(test_db_path) + "-wal"), Path(str(test_db_path) + "-shm")]:
        if p.exists():
            p.unlink()

    # Pre-init schema
    init_db = FlashpointDB(test_db_path)
    init_db.add_notification("Init", "Database ready")

    total_workers = 20
    py_workers = 10
    node_workers = 10
    iterations_per_worker = 10

    print(f"[gate1] Launching {total_workers} concurrent workers ({py_workers} Python + {node_workers} Node.js)...")
    start_time = time.time()

    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=total_workers) as executor:
        futures = []
        for wid in range(py_workers):
            futures.append(executor.submit(run_python_worker, wid, str(test_db_path), iterations_per_worker))
        for wid in range(node_workers):
            futures.append(executor.submit(run_node_worker, wid + 100, str(test_db_path), iterations_per_worker))

        for f in concurrent.futures.as_completed(futures):
            results.append(f.result())

    elapsed = time.time() - start_time
    total_written = sum(r["written"] for r in results)
    all_errors = [err for r in results for err in r["errors"]]

    print(f"[gate1] Finished in {elapsed:.2f}s | Total writes: {total_written} | Errors: {len(all_errors)}")
    if all_errors:
        print("[gate1] FAILED with concurrency errors:", all_errors[:5])
        sys.exit(1)

    expected_writes = (py_workers + node_workers) * iterations_per_worker
    assert total_written == expected_writes, f"Expected {expected_writes} writes, got {total_written}"

    # Verify rows in DB
    verify_db = FlashpointDB(test_db_path)
    kpis = verify_db.get_kpis()
    print(f"[gate1] Verified KPIs in stress DB: {kpis}")
    assert kpis["totalJobs"] == expected_writes, f"Expected {expected_writes} jobs in DB, found {kpis['totalJobs']}"

    # Clean up stress DB
    for p in [test_db_path, Path(str(test_db_path) + "-wal"), Path(str(test_db_path) + "-shm")]:
        if p.exists():
            try:
                p.unlink()
            except Exception:
                pass

    print("[gate1] ALL GATE 1 REQUIREMENTS 100% VERIFIED!")

if __name__ == "__main__":
    main()

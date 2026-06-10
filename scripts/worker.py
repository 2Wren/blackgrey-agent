from __future__ import annotations

import argparse
import os
import time
from pathlib import Path

from blackgrey_agent.agent import AgentToolbox
from blackgrey_agent.storage import SQLiteStore


def run_once(db: str, config: str) -> dict:
    store = SQLiteStore(db)
    toolbox = AgentToolbox(store, config)
    collect = toolbox.collect_configured_sources({})
    pipeline = toolbox.process_pipeline({"limit": 500})
    leads = toolbox.aggregate_leads({})
    return {"collect": collect, "pipeline": pipeline, "leads": leads}


def main() -> None:
    parser = argparse.ArgumentParser(description="Blackgrey Agent background worker")
    parser.add_argument("--db", default=os.getenv("BLACKGREY_DB", "data/blackgrey.db"))
    parser.add_argument("--config", default=os.getenv("SOURCE_CONFIG_PATH", "config/sources.json"))
    parser.add_argument("--interval", type=int, default=30)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--worker-id", default="worker")
    args = parser.parse_args()

    Path(args.db).parent.mkdir(parents=True, exist_ok=True)
    while True:
        result = run_once(args.db, args.config)
        print(f"[{args.worker_id}] collect={result['collect'].get('raw_saved', 0)} samples={result['pipeline'].get('samples_saved', 0)} leads={result['leads'].get('lead_count', 0)}", flush=True)
        if args.once:
            break
        time.sleep(args.interval)


if __name__ == "__main__":
    main()

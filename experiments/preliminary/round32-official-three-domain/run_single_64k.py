"""Run Round 32 with the verified single-slot 64K context configuration."""

from collections import Counter
import time

import run as experiment


if __name__ == "__main__":
    experiment.WORKERS = 1
    experiment.CONTEXT = 65536
    write_atomic = experiment.write

    def write_checkpoint(path, data):
        if path.name == "PROGRESS.json":
            # Cached trajectories already on disk count from the first update.
            counts = Counter(
                item.name.split("-", 1)[0]
                for item in (path.parent / "formal").glob("*.json")
            )
            data = {
                **data,
                "completed": sum(counts.values()),
                "by_domain": {domain: counts[domain] for domain in data["by_domain"]},
            }
        for attempt in range(20):
            try:
                write_atomic(path, data)
                return
            except PermissionError:
                # Windows readers may briefly hold the target open during replace().
                if attempt == 19:
                    raise
                time.sleep(0.1)

    experiment.write = write_checkpoint
    experiment.run()

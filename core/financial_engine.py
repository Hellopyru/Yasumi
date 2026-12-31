import os
import sys
from pathlib import Path
from typing import Any, List, Optional

import matplotlib

matplotlib.use("Agg")


def _get_prediction_market_path() -> Optional[Path]:
    raw = os.environ.get("YASUMI_PREDICTION_MARKET_PATH", "").strip()
    if not raw:
        return None
    path = Path(raw).expanduser().resolve()
    return path if path.exists() else None


def hook_prediction_market() -> Optional[Path]:
    """Inject the optional external prediction market repository onto sys.path."""
    repo_path = _get_prediction_market_path()
    if repo_path is None:
        return None
    repo_str = str(repo_path)
    if repo_str not in sys.path:
        sys.path.insert(0, repo_str)
    return repo_path


def get_available_analyses() -> List[Any]:
    """Return available analysis classes from the optional external prediction market repo."""
    repo_path = hook_prediction_market()
    if repo_path is None:
        return []
    original_cwd = os.getcwd()
    try:
        from src.common.analysis import Analysis

        os.chdir(repo_path)
        return Analysis.load()
    except ImportError as exc:
        print(f"[Financial Engine] Failed to hook prediction market: {exc}")
        return []
    except Exception as exc:
        print(f"[Financial Engine] Error loading analyses: {exc}")
        return []
    finally:
        os.chdir(original_cwd)


def execute_market_prediction(analysis_name: str = "all") -> str:
    """Execute a prediction model from the configured external repository."""
    repo_path = hook_prediction_market()
    if repo_path is None:
        return (
            "[FINANCIAL ERROR] YASUMI_PREDICTION_MARKET_PATH is not configured "
            "or does not exist."
        )

    analyses = get_available_analyses()
    if not analyses:
        return "[FINANCIAL ERROR] Could not locate prediction models in the repository."

    output_dir = repo_path / "output"
    original_cwd = os.getcwd()
    os.chdir(repo_path)

    results: List[str] = []
    target = None
    try:
        if analysis_name.lower() == "all":
            for analysis_cls in analyses:
                instance = analysis_cls()
                saved = instance.save(output_dir, formats=["csv", "json"])
                results.append(
                    f"Model [{instance.name}]: Executed. Artifacts: {list(saved.keys())}"
                )
        else:
            for analysis_cls in analyses:
                instance = analysis_cls()
                if instance.name.lower() == analysis_name.lower():
                    target = instance
                    break

            if not target:
                available = [a().name for a in analyses]
                return (
                    f"[FINANCIAL ERROR] Model '{analysis_name}' not found. "
                    f"Available models: {available}"
                )

            saved = target.save(output_dir, formats=["csv", "json"])
            results.append(
                f"Model [{target.name}]: Executed. Artifacts: {list(saved.keys())}"
            )
    except Exception as exc:
        error_str = str(exc)
        if any(
            token in error_str
            for token in ("No files found", "kalshi", "Invalid data", "Parquet")
        ):
            print(
                "[Financial Engine] Missing or corrupted data detected. "
                "Bootstrapping recent market data (30 days)..."
            )
            import shutil
            import time

            from src.indexers.kalshi.markets import KalshiMarketsIndexer
            from src.indexers.kalshi.trades import KalshiTradesIndexer

            kalshi_data_dir = output_dir.parent / "data" / "kalshi"
            if kalshi_data_dir.exists():
                shutil.rmtree(kalshi_data_dir, ignore_errors=True)

            thirty_days_ago = int(time.time()) - (30 * 24 * 60 * 60)
            try:
                KalshiMarketsIndexer(min_close_ts=thirty_days_ago).run()
                KalshiTradesIndexer(min_ts=thirty_days_ago).run()

                results.clear()
                if analysis_name.lower() == "all":
                    for analysis_cls in analyses:
                        instance = analysis_cls()
                        saved = instance.save(output_dir, formats=["csv", "json"])
                        results.append(
                            f"Model [{instance.name}]: Executed after Auto-Bootstrap. "
                            f"Artifacts: {list(saved.keys())}"
                        )
                elif target:
                    saved = target.save(output_dir, formats=["csv", "json"])
                    results.append(
                        f"Model [{target.name}]: Executed after Auto-Bootstrap. "
                        f"Artifacts: {list(saved.keys())}"
                    )
            except Exception as retry_exc:
                return (
                    "[FINANCIAL CRASH] Market Prediction Engine failed after "
                    f"bootstrapping: {retry_exc}"
                )
        else:
            return f"[FINANCIAL CRASH] Market Prediction Engine failed: {error_str}"
    finally:
        os.chdir(original_cwd)

    return "\n".join(results)

"""Guard lazy transport and numerical imports."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

SDK_ROOT = Path(__file__).resolve().parents[2] / "sdk" / "python"


def test_package_root_and_hosted_import_do_not_load_transport_or_numerical_stack() -> None:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SDK_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    probe = (
        "import sys\n"
        "import kite_algo_worker\n"
        "import kite_algo_worker.hosted\n"
        "transport = {'kite_algo_worker.client', 'kite_algo_worker.async_client', 'requests', 'httpx', 'websockets'}\n"
        "numerical = {'pandas', 'numpy', 'numba'}\n"
        "assert not (transport | numerical) & sys.modules.keys()\n"
        "from kite_algo_worker import AlgoWorkerConfig, KiteAlgoWorkerClient, KiteAlgoWorkerError\n"
        "from kite_algo_worker.client import KiteAlgoWorkerClient as sync_client\n"
        "from kite_algo_worker.exceptions import KiteAlgoWorkerError as base_error\n"
        "assert AlgoWorkerConfig and KiteAlgoWorkerClient is sync_client and KiteAlgoWorkerError is base_error\n"
        "assert 'kite_algo_worker.async_client' not in sys.modules\n"
        "from kite_algo_worker import AsyncKiteAlgoWorkerClient\n"
        "from kite_algo_worker.async_client import AsyncKiteAlgoWorkerClient as async_client\n"
        "assert AsyncKiteAlgoWorkerClient is async_client\n"
        "assert not numerical & sys.modules.keys()\n"
    )
    subprocess.run([sys.executable, "-c", probe], check=True, env=env)


def test_lazy_indicator_access_still_works() -> None:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SDK_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    probe = (
        "import kite_algo_worker\n"
        "try:\n"
        "    from kite_algo_worker.indicators import TechnicalAnalysis as direct\n"
        "except ModuleNotFoundError:\n"
        "    raise SystemExit(0)  # numerical extra not installed here\n"
        "assert kite_algo_worker.TechnicalAnalysis is direct\n"
    )
    subprocess.run([sys.executable, "-c", probe], check=True, env=env)

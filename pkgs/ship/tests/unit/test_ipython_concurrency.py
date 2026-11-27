"""Concurrent executions on the one kernel each get their own output."""

import asyncio

import pytest

pytestmark = pytest.mark.unit


def test_concurrent_executions_keep_their_own_output(tmp_path, monkeypatch):
    from app.components import ipython

    monkeypatch.setattr(ipython, "get_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(ipython, "WORKSPACE_ROOT", tmp_path)

    async def run():
        try:
            # Fast and slow ones interleaved, as parallel tool calls send them.
            codes = [
                f"import time; time.sleep({0.05 * (i % 3)}); print('out-{i}')"
                for i in range(12)
            ]
            results = await asyncio.gather(
                *(
                    ipython.execute_code(ipython.ExecuteCodeRequest(code=c))
                    for c in codes
                )
            )
        finally:
            await ipython.shutdown_kernel()
        return results

    results = asyncio.run(run())
    for i, result in enumerate(results):
        assert result.success, result
        assert result.output["text"] == f"out-{i}"

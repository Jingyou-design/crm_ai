import asyncio
from contextlib import asynccontextmanager

from cube_sandbox_backend import CubeSandboxBackend, ReadFileType
from cubesandbox import Sandbox as CubeSandbox

from app.policy.config import settings


@asynccontextmanager
async def create_process_backend(thread_id: str):
    """旧沙盒（process_sandbox，需 PROCESS_SANDBOX_URL）。

    依赖与 cube 沙盒的 deepagents>=0.7 不兼容，已从 dependencies 移除，
    此处按需导入；恢复 vendor/wheels 里对应的包即可继续使用。
    """
    from langchain_process_sandbox import ProcessSandbox
    from process_sandbox import Sandbox

    sandbox = Sandbox.create(thread_id=thread_id)
    backend = ProcessSandbox(sandbox=sandbox)
    try:
        yield backend
    finally:
        await asyncio.to_thread(sandbox.close)


SANDBOX_TIMEOUT_SECONDS = 20 * 60


@asynccontextmanager
async def create_cube_backend(thread_id: str):
    distribution_scope = [
        item.strip()
        for item in settings.cube_distribution_scope.split(",")
        if item.strip()
    ]
    sandbox = await asyncio.to_thread(
        CubeSandbox.create,
        timeout=SANDBOX_TIMEOUT_SECONDS,
        lifecycle={"on_timeout": "kill", "auto_resume": False},
        metadata={"thread_id": thread_id},
        distribution_scope=distribution_scope or None,
    )
    backend = CubeSandboxBackend(
        sandbox=sandbox,
        supported_read_types={ReadFileType.TEXT},
    )
    try:
        yield backend
    finally:
        await asyncio.to_thread(sandbox.kill)

import asyncio
import os
import shlex
import stat
from typing import Dict, Any, Optional
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from jupyter_client.manager import AsyncKernelManager
from ..workspace import get_workspace_dir, WORKSPACE_ROOT

router = APIRouter()

PROXY_ENV_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
)

# 单例内核管理器
_kernel_manager: Optional[AsyncKernelManager] = None
# One client for every execution, its channels started once per kernel.
_client = None
_client_kernel_id: Optional[str] = None
# One kernel operation at a time (execute, restart, shutdown). The kernel runs
# executions one by one anyway, but every client sees the whole IOPub stream:
# concurrent requests read each other's output and idle status, and returned
# another call's output or none. The shared client has one reader at a time.
_kernel_lock = asyncio.Lock()


class ExecuteCodeRequest(BaseModel):
    code: str
    timeout: int = 30
    silent: bool = False


class ExecuteCodeResponse(BaseModel):
    success: bool
    execution_count: Optional[int] = None
    output: dict = {}
    error: Optional[str] = None


class KernelStatusResponse(BaseModel):
    status: str
    has_kernel: bool
    workspace: str


async def get_or_create_kernel() -> AsyncKernelManager:
    """获取或创建单例内核管理器"""
    global _kernel_manager
    if _kernel_manager is None:
        # 确保 workspace 目录存在
        workspace_dir = get_workspace_dir()

        # 创建新的内核管理器，在启动时设置工作目录
        km: AsyncKernelManager = AsyncKernelManager()
        # 通过 cwd 参数在启动时设置工作目录
        await km.start_kernel(cwd=str(workspace_dir))
        _kernel_manager = km

        # 执行静态初始化代码（字体配置等）
        await _init_kernel_matplotlib(km)

    return _kernel_manager


async def ensure_kernel_running(km: AsyncKernelManager):
    """确保内核正在运行"""
    if not km.has_kernel or not await km.is_alive():
        workspace_dir = get_workspace_dir()
        await km.start_kernel(cwd=str(workspace_dir))
        await _init_kernel_matplotlib(km)


def _load_env_file() -> dict[str, str]:
    """从 .bay_env.sh 加载环境变量"""
    env_file = WORKSPACE_ROOT / ".bay_env.sh"
    # In the agent's workspace: a regular file of sane size only (a FIFO
    # would block the event loop, and with it the whole server).
    if not env_file.is_file() or env_file.stat().st_size > 1024 * 1024:
        return {}

    env_vars = {}
    try:
        fd = os.open(env_file, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            return {}
        with os.fdopen(fd, "r", encoding="utf-8") as f:
            for line in f.read(1024 * 1024).splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                try:
                    parts = shlex.split(line, posix=True)
                except ValueError:
                    continue
                if parts and parts[0] == "export":
                    parts = parts[1:]
                for part in parts:
                    if "=" in part:
                        key, _, value = part.partition("=")
                        env_vars[key.strip()] = value
    except Exception as e:
        print(f"Warning: Failed to load env file: {e}")

    return env_vars


def _load_runtime_env() -> dict[str, str]:
    env_vars = _load_env_file()
    for key in PROXY_ENV_KEYS:
        if value := os.environ.get(key):
            env_vars.setdefault(key, value)
    return env_vars


# 静态初始化代码（matplotlib 字体配置等，不包含任何动态内容）
# 注意：字体缓存已在 Docker 构建阶段预热，这里不再清理/重建
_KERNEL_INIT_CODE = """
import matplotlib.pyplot as plt
import matplotlib.font_manager as fm
import warnings
warnings.filterwarnings('ignore', category=UserWarning, module='matplotlib')

# 使用构建时预热的字体缓存（不再清理和重建）
# 如果缓存不存在，才会自动重建

# 配置中文字体 + emoji fallback
font_candidates = [
    'Noto Sans CJK SC',
    'Noto Sans CJK JP',
    'Noto Sans CJK TC',
    'WenQuanYi Zen Hei',
    'WenQuanYi Micro Hei',
]

# 检查 Symbola 字体是否可用
symbola_available = any('Symbola' in f.name for f in fm.fontManager.ttflist)
if symbola_available:
    # 将 Symbola 加入 fallback 列表（用于 emoji）
    font_candidates.append('Symbola')

noto_color_emoji_available = any('Noto Color Emoji' in f.name for f in fm.fontManager.ttflist)
if noto_color_emoji_available:
    font_candidates.append('Noto Color Emoji')

font_candidates.append('DejaVu Sans')

plt.rcParams['font.sans-serif'] = font_candidates
plt.rcParams['axes.unicode_minus'] = False
"""


async def _init_kernel_matplotlib(km: AsyncKernelManager):
    """初始化内核的 matplotlib 配置

    执行静态初始化代码来配置中文字体等。
    工作目录已在 start_kernel(cwd=...) 时设置。
    """
    kc = await _ready_client(km)
    try:
        # 组装环境变量注入代码
        env_vars = _load_runtime_env()
        env_setup_code = ""
        if env_vars:
            env_setup_code = "import os\n"
            for k, v in env_vars.items():
                # 使用 repr 处理转义字符
                env_setup_code += f"os.environ[{repr(k)}] = {repr(v)}\n"

        # 组合完整初始化代码
        full_init_code = env_setup_code + _KERNEL_INIT_CODE

        # 执行初始化代码
        msg_id = kc.execute(full_init_code, silent=True, store_history=False)

        # 等待执行完成. One deadline for the whole wait: a kernel that keeps
        # printing (the agent's startup hooks) must not hold it forever.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 15
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            try:
                msg = await asyncio.wait_for(kc.get_iopub_msg(), timeout=remaining)
                if (
                    _is_reply_to(msg, msg_id)
                    and msg["msg_type"] == "status"
                    and msg["content"].get("execution_state") == "idle"
                ):
                    break
            except asyncio.TimeoutError:
                break

    except Exception as e:
        print(f"Warning: Failed to initialize matplotlib: {e}")


async def _ready_client(km: AsyncKernelManager):
    """The shared client of the running kernel, its IOPub subscription live.

    A client made per request may join IOPub after a fast execution's output
    has gone out (ZeroMQ drops messages to late subscribers) and see only the
    idle status. The shared one is made, and waited for, once per kernel.
    """
    global _client, _client_kernel_id
    if _client is not None and _client_kernel_id == km.kernel_id:
        return _client
    if _client is not None:
        _client.stop_channels()
        _client = None
    kc = km.client()
    kc.start_channels()
    try:
        await kc.wait_for_ready(timeout=30)
    except Exception:
        kc.stop_channels()
        raise
    _client, _client_kernel_id = kc, km.kernel_id
    return kc


def _is_reply_to(msg: Dict[str, Any], msg_id: str) -> bool:
    """IOPub carries every execution's messages, concurrent ones included:
    an execution reads only those sent in reply to its own request."""
    return (msg.get("parent_header") or {}).get("msg_id") == msg_id


async def execute_code_in_kernel(
    km: AsyncKernelManager, code: str, timeout: int = 30, silent: bool = False
) -> Dict[str, Any]:
    """在内核中执行代码 (callers hold _kernel_lock)"""
    await ensure_kernel_running(km)

    try:
        kc = await _ready_client(km)
        # 执行代码
        msg_id = kc.execute(code, silent=silent, store_history=not silent)

        outputs = {
            "text": "",
            "images": [],
        }
        plains = []
        execution_count = None
        error = None

        # 等待执行完成; other executions' messages do not extend the timeout.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            try:
                msg = await asyncio.wait_for(
                    kc.get_iopub_msg(), timeout=max(0.0, deadline - loop.time())
                )
                if not _is_reply_to(msg, msg_id):
                    # Another execution's output, or its idle status.
                    continue
                msg_type = msg["msg_type"]
                content = msg["content"]

                if msg_type == "execute_input":
                    execution_count = content.get("execution_count")
                elif msg_type == "execute_result":
                    data = content.get("data", {})
                    if isinstance(data, dict):
                        if "text/plain" in data:
                            plains.append(data["text/plain"])
                        if "image/png" in data:
                            outputs["images"].append({"image/png": data["image/png"]})
                elif msg_type == "display_data":
                    data = content.get("data", {})
                    if isinstance(data, dict) and "image/png" in data:
                        outputs["images"].append({"image/png": data["image/png"]})
                    elif "text/plain" in data:
                        plains.append(data["text/plain"])
                elif msg_type == "stream":
                    plains.append(content.get("text", ""))
                elif msg_type == "error":
                    error = "\n".join(content.get("traceback", []))
                elif msg_type == "status" and content.get("execution_state") == "idle":
                    # 执行完成
                    break

            except asyncio.TimeoutError:
                error = f"Code execution timed out after {timeout} seconds"
                break

        outputs["text"] = "".join(plains).strip()

        return {
            "success": error is None,
            "execution_count": execution_count,
            "output": outputs,
            "error": error,
        }

    except Exception as e:
        print(f"Error during code execution: {e}")
        return {
            "success": False,
            "execution_count": None,
            "output": {},
            "error": f"Execution error: {str(e)}",
        }


@router.post("/exec", response_model=ExecuteCodeResponse)
async def execute_code(request: ExecuteCodeRequest):
    """执行 IPython 代码"""
    try:
        async with _kernel_lock:
            km = await get_or_create_kernel()
            result = await execute_code_in_kernel(
                km, request.code, timeout=request.timeout, silent=request.silent
            )

        return ExecuteCodeResponse(
            success=result["success"],
            execution_count=result["execution_count"],
            output=result["output"],
            error=result["error"],
        )

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to execute code: {str(e)}")


@router.get("/kernel/status", response_model=KernelStatusResponse)
async def get_kernel_status():
    """获取内核状态"""
    try:
        global _kernel_manager

        if _kernel_manager is None:
            return KernelStatusResponse(
                status="not_started",
                has_kernel=False,
                workspace=str(WORKSPACE_ROOT),
            )

        km = _kernel_manager
        status = "unknown"

        if km.has_kernel:
            if await km.is_alive():
                status = "alive"
            else:
                status = "dead"

        return KernelStatusResponse(
            status=status,
            has_kernel=km.has_kernel,
            workspace=str(WORKSPACE_ROOT),
        )
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to get kernel status: {str(e)}"
        )


@router.post("/kernel/restart")
async def restart_kernel():
    """重启内核"""
    try:
        global _kernel_manager

        async with _kernel_lock:
            if _kernel_manager is not None:
                await _kernel_manager.shutdown_kernel()
                _kernel_manager = None

            # 创建新的内核
            await get_or_create_kernel()

        return {
            "success": True,
            "message": "Kernel restarted successfully",
        }
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to restart kernel: {str(e)}"
        )


@router.delete("/kernel")
async def shutdown_kernel():
    """关闭内核"""
    try:
        global _kernel_manager

        async with _kernel_lock:
            if _kernel_manager is None:
                raise HTTPException(status_code=404, detail="Kernel not found")

            await _kernel_manager.shutdown_kernel()
            _kernel_manager = None

        return {
            "success": True,
            "message": "Kernel shutdown successfully",
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to shutdown kernel: {str(e)}"
        )

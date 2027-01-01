"""技能运行环境相关异常类型（供 runtime_env / installer / env_coord 共用，避免循环导入）。"""
from __future__ import annotations


class EnvError(Exception):
    """面向用户的技能环境错误（消息必须已脱敏，不包含环境字典、凭证或原始异常）。"""


class EnvCancelled(Exception):
    """操作被用户主动取消（仅由显式取消事件或取消请求产生）。"""


class EnvTimeout(EnvError):
    """子进程或阶段超时（不是取消）。"""


class EnvFailure(EnvError):
    """带稳定原因码失败（F04）。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class EnvOperationBusy(EnvError):
    """同一项目已有其他技能环境写操作在进行（F06）。"""

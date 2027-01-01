"""ArchCode 应用级与项目级数据目录的统一定义。"""

from __future__ import annotations

import os
import json
from pathlib import Path


def application_root() -> Path:
    """返回 ArchCode 当前源码/安装根目录。"""
    return Path(__file__).resolve().parent.parent


def application_data_dir() -> Path:
    """返回当前 ArchCode 环境的用户级数据目录。"""
    if os.environ.get("ARCHCODE_RUNTIME") == "desktop":
        root = Path(os.environ["ARCHCODE_DATA_DIR"])
        if not root.is_absolute() or not root.is_dir():
            raise ValueError("桌面数据目录不可用")
        return root
    return application_root() / ".archcode"


def project_data_dir(work_dir: str | Path) -> Path:
    """返回启动时指定工作项目的数据目录。"""
    project = Path(work_dir).resolve()
    if os.environ.get("ARCHCODE_RUNTIME") == "desktop":
        config = application_data_dir() / "storage.json"
        if config.exists():
            target = json.loads(config.read_text("utf8")).get("projects", {}).get(os.path.normcase(str(project)))
            if target:
                if not Path(target).is_absolute() or not Path(target).is_dir():
                    raise ValueError("项目数据目录不可用")
                return Path(target)
    return project / ".archcode"


def project_skills_dir(work_dir: str | Path) -> Path:
    """项目级 Skill 目录(优先级最高,随 Git 共享)。"""
    return project_data_dir(work_dir) / "skills"


def application_skills_dir() -> Path:
    """用户级 Skill 目录(个人跨项目;本地学习项目,不落 C 盘)。"""
    return application_data_dir() / "skills"


def project_skill_envs_dir(work_dir: str | Path) -> Path:
    """项目级第三方 Skill 隔离 Python 环境根目录（跟随项目数据目录，支持桌面迁移配置）。"""
    return project_data_dir(work_dir) / "skill-envs"


def project_agents_dir(work_dir: str | Path) -> Path:
    """项目级 agent 定义目录(优先级最高,随 Git 共享;sub-agent-design §4.2)。"""
    return project_data_dir(work_dir) / "agents"


def application_agents_dir() -> Path:
    """用户级 agent 定义目录(个人跨项目;本地学习项目不落 C 盘,§4.2)。"""
    return application_data_dir() / "agents"


def debug_log_path(work_dir: str | Path) -> Path:
    """项目级调试日志文件(日志最小集,deferred-designs #4)。

    落在 `<work_dir>/.archcode/debug.log`——按路径纪律是项目级数据,绝不进源码根。
    目录已存在(project_data_dir 会 mkdir),此处只给路径。
    """
    return project_data_dir(work_dir) / "debug.log"


def worktrees_dir(work_dir: str | Path) -> Path:
    """worktree 统一落点(worktree-design §3.1):`<work_dir>/.archcode/worktrees/`。

    项目级数据跟项目走(与 sessions/skills 同住);自身 gitignore 不入库。
    session 文件与副本目录的路径一律经这里取。
    """
    return project_data_dir(work_dir) / "worktrees"


def teams_dir(work_dir: str | Path) -> Path:
    """teams 落点(agent-teams-design §4.1,2026-10-07 定稿项目级):
    `<work_dir>/.archcode/teams/`——团队生命周期绑项目、防跨工作区同名撞车、
    与 sessions 同款。config/tasks/mailbox/transcripts 都在这下面。
    """
    return project_data_dir(work_dir) / "teams"

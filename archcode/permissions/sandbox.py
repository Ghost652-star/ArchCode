"""路径沙箱 —— 权限判定第二层。

确保文件操作（读/写）只发生在允许的目录范围内，
防止 LLM 通过工具调用读取或修改沙箱外的敏感文件。
"""

from __future__ import annotations

import tempfile
from pathlib import Path


class PathSandbox:
    """路径白名单校验器。

    所有文件类工具（ReadFile / WriteFile / EditFile / Glob / Grep）
    操作的目标路径必须落在 allowed_roots 内，否则 deny。

    默认白名单：
    - work_dir（项目根目录）
    - 系统临时目录（tempfile.gettempdir()）
    - 用户通过 extra_allowed 添加的额外路径
    """

    def __init__(
        self,
        project_root: str,
        extra_allowed: list[str] | None = None,
    ) -> None:
        root = Path(project_root).resolve()
        self.memory_resolver = None
        self.result_dir: Path | None = None
        self.plan_target: Path | None = None
        self._allowed_roots: list[Path] = [
            root,
            Path(tempfile.gettempdir()).resolve(),
        ]
        if extra_allowed:
            for p in extra_allowed:
                self._allowed_roots.append(Path(p).resolve())

    @property
    def project_root(self) -> Path:
        return self._allowed_roots[0]

    def target(self, path: str, *, read_result: bool = False) -> Path:
        """Resolve existing ancestors (including links) and normalize missing suffixes."""
        if path.lower().startswith("attachment:"):
            from archcode.attachments.vision import resolve_link
            if read_result:
                return resolve_link(path)
            raise ValueError("附件仅允许 ReadFile 读取")
        if path.lower().startswith("memory:"):
            scope, _, relative = path.removeprefix("memory://").partition("/")
            if read_result and self.memory_resolver and scope in ("user", "project"):
                target = self.memory_resolver(scope, relative)
                if target:
                    return target
            raise ValueError("无效的记忆链接，仅允许 ReadFile 读取有效条目")
        p = Path(path).expanduser()
        if not p.is_absolute():
            p = self.project_root / p
        resolved = p.resolve()
        from archcode.paths import project_data_dir
        if resolved.is_relative_to((project_data_dir(self.project_root) / "attachments").resolve()):
            raise ValueError("附件存储仅允许通过授权链接访问")
        if resolved == self.plan_target:
            return resolved
        if (read_result and self.result_dir is not None and resolved.parent == self.result_dir
                and resolved.suffix == ".txt" and resolved.is_file()):
            return resolved
        if not any(resolved.is_relative_to(root) for root in self._allowed_roots):
            raise ValueError(f"路径 {path} 超出沙箱范围")
        return resolved

    def check(self, path: str, *, read_result: bool = False) -> tuple[bool, str]:
        try:
            self.target(path, read_result=read_result)
            return True, ""
        except (OSError, ValueError, RuntimeError) as exc:
            return False, str(exc)

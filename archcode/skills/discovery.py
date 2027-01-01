"""第三方技能附件格式候选识别与关联预检（R02）。

原则：
- 只读已解析 frontmatter 元数据（name/description/file_types/requires），不读技能脚本、不读附件正文、不调模型。
- 首版弱匹配仅支持 PDF 与 DOCX 的独立格式词；泛称 document、模块名内部子串不作确证。
- 推荐顺序：项目人工绑定（失效不自动转移） > 显式 file_types > 弱匹配候选；弱匹配 legacy status 绝不标 available。
- 返回保留旧 status/detail/skill_id 字段，增量提供 candidates/reason_code/match_kind/binding/env。
"""
from __future__ import annotations

import re
from pathlib import Path

from archcode.skills import deps
from archcode.skills.bindings import get_bindings, get_session_choice
from archcode.skills.manage import scan_inventory

_WEAK_PATTERNS = {
    "pdf": re.compile(r"(?<![A-Za-z0-9])pdf(?![A-Za-z0-9])", re.IGNORECASE),
    "docx": re.compile(r"(?<![A-Za-z0-9])(?:docx|word)(?![A-Za-z0-9])", re.IGNORECASE),
}

_FORMAT_RECIPE = {
    "pdf": "pdf-text-pypdf",
    "docx": "docx-text-python-docx",
}


def weak_evidence(name: str, description: str, ext: str) -> str | None:
    rx = _WEAK_PATTERNS.get(ext)
    if not rx:
        return None
    if rx.search(name or ""):
        return f"名称包含独立格式词「{ext.upper() if ext == 'pdf' else 'DOCX/Word'}」"
    m = rx.search(description or "")
    if m:
        return f"描述包含独立格式词「{m.group(0)}」"
    return None


def skill_candidate_formats(m_name: str, m_desc: str, file_types: list[str]) -> list[dict]:
    out = [{"ext": ft, "kind": "explicit", "reason": "frontmatter file_types 显式声明"} for ft in file_types]
    seen = {ft for ft in file_types}
    for ext in ("pdf", "docx"):
        if ext in seen:
            continue
        ev = weak_evidence(m_name, m_desc, ext)
        if ev:
            out.append({"ext": ext, "kind": "weak", "reason": ev + "（弱候选，非确证）"})
    return out


def _candidate_public(item: dict, match_kind: str, reason_text: str) -> dict:
    return {
        "skill_id": item["id"],
        "name": item["name"],
        "source": item["source"],
        "relative_path": item["relative_path"],
        "enabled": item["enabled"],
        "active": item["active"],
        "shadowed_by": item.get("shadowed_by"),
        "match_kind": match_kind,
        "reason_text": reason_text,
    }


def _env_check_for_item(work_dir, item: dict | None, ext: str, explicit_basis: bool) -> dict:
    """计算环境核验摘要；explicit_basis=True 表示 explicit file_types 且仅按显式 requires 判旧 status。"""
    from archcode.skills.runtime_env import resolve_skill_env, default_python_path

    reqs: list[dict] = []
    recipe_id = _FORMAT_RECIPE.get(ext)
    recipe_label = ""
    if item is not None and item.get("declared_requires"):
        reqs = deps.requirements_from_names(item["declared_requires"])
        basis = "explicit_requires"
    elif item is not None and recipe_id and not explicit_basis:
        reqs = deps.requirements_for_recipe(recipe_id)
        recipe_label = deps.RECIPES[recipe_id]["title"]
        basis = "recipe"
    else:
        basis = "none"

    res = resolve_skill_env(work_dir)
    env_state = res.get("state")
    if env_state == "ready":
        target = "project_skill_env"
        py = res["python"]
    elif env_state == "not_configured":
        target = "default_path_python"
        py = default_python_path()
    else:
        # 配置损坏/环境失效/需重建：明确提示，绝不改用默认或其他目录假装可用
        target = "unavailable"
        py = None
    base_out = {
        "target": target, "env_state": env_state, "state_reason": res.get("state_reason", ""),
        "env_owner_project": res.get("owner_project"), "inherited": bool(res.get("inherited")),
        "interpreter": py,
        "basis": basis, "recipe_id": recipe_id if basis == "recipe" else None,
        "recipe_label": recipe_label, "recipe_scope": (deps.RECIPES.get(recipe_id, {}).get("scope", "") if basis == "recipe" else ""),
        "missing": [], "unknown": [], "results": [], "ok": True,
    }
    if not reqs:
        return base_out
    if target == "unavailable":
        return {**base_out, "ok": False}
    probe = deps.probe_python_env(py, reqs) if py else None
    results = probe["results"] if probe else []
    return {
        **base_out,
        "missing": [r["key"] for r in results if r["status"] == "missing"],
        "unknown": [r["key"] for r in results if r["status"] == "unknown"],
        "results": results, "ok": bool(probe and probe.get("ok")),
    }


def _deps_status_and_detail(env: dict, skill_name: str, prefix: str) -> tuple[str, str]:
    if env.get("basis") == "none":
        return "available", f"{prefix}（可通过 {skill_name} 技能处理；附件内容可读性以实际读取为准）"
    if env.get("env_state") in ("invalid_config", "broken", "needs_rebuild", "error"):
        why = env.get("state_reason") or "环境不可用"
        return "unknown", f"技能运行环境不可用：{why}（未改用其他目录或默认解释器判断）"
    if env["missing"]:
        return "missing_dep", f"缺少依赖：{'、'.join(env['missing'])}（{skill_name}）"
    if env["unknown"] or not env.get("ok"):
        return "unknown", f"运行依赖未核实（{'、'.join(env.get('unknown') or []) or '查询失败'}），可先检查运行环境"
    return "available", f"{prefix}（{skill_name} 所需 {env.get('basis') == 'recipe' and '基础配方依赖已就绪' or '声明依赖已就绪'}；实际解析以执行证据为准）"


def attachment_match(work_dir: str | Path, ext: str, attachment_id: str | None = None, session_id: str | None = None) -> dict:
    clean = (ext or "").strip().lower().lstrip(".")
    items, _ = scan_inventory(work_dir)
    by_key = {}
    for it in items:
        from archcode.skills.bindings import _safe_entry_key
        by_key[(it["source"], _safe_entry_key(work_dir, it))] = it

    base = {
        "ext": clean,
        "status": "unknown",
        "detail": "",
        "reason_code": "no_match",
        "match_kind": None,
        "candidates": [],
        "binding": None,
        "conflict": False,
    }

    def add_candidate(it: dict, kind: str, why: str):
        base["candidates"].append(_candidate_public(it, kind, why))

    def env_for(it: dict | None, explicit_basis: bool) -> dict:
        if it is None:
            return {"missing": [], "unknown": [], "results": [], "basis": "none", "ok": True, "env_state": None}
        declared = deps.requirements_from_names([])  # 详情接口不反复扫描 detail，显式 requires 列表从 item 取或现算
        # scan_inventory 未含 declared_requires，现取一次解析元数据
        from archcode.skills.manage import _parse_at
        m, _ = _parse_at(Path(it["path"]), Path(work_dir).resolve())
        rec = dict(it, declared_requires=list(m.requires) if m else [])
        return _env_check_for_item(work_dir, rec, clean, explicit_basis)

    # 0) 会话级「按普通文件发送」或「仅本次选择」
    choice = get_session_choice(session_id, attachment_id)
    base["session_choice"] = choice
    if choice and choice.get("mode") == "plain":
        base.update({"reason_code": "plain_file_requested", "detail": "已选择按普通文件发送（本次不使用技能提示）"})
        return base

    bindings_info = get_bindings(work_dir)
    b = (bindings_info.get("bindings") or {}).get(clean)
    base["binding"] = b

    # 1) 会话级「仅本次选择」优先
    if choice and choice.get("mode") == "choose" and choice.get("target"):
        t = choice["target"]
        it = by_key.get((t["source"], t["entry"]))
        if it is None or not it["enabled"] or not it["active"]:
            st = "disabled" if it is not None and not it["enabled"] else "unknown"
            base.update({"status": st, "reason_code": "choice_invalid",
                         "detail": "所选技能已失效或禁用，未自动切换其他技能"})
            if it:
                base["skill_name"], base["skill_id"] = it["name"], it["id"]
            return base
        base["candidates"].append(_candidate_public(it, "binding", "本会话仅本次指定"))
        env = env_for(it, True)
        base["env"] = env
        st, dt = _deps_status_and_detail(env, it["name"], "本会话指定技能可用")
        base.update({"status": st, "detail": dt, "reason_code": "session_choice", "match_kind": "choice",
                     "skill_name": it["name"], "skill_id": it["id"]})
        return base

    # 收集格式相关候选：显式与弱匹配（只看元数据）
    explicit = []
    weak = []
    for it in items:
        if clean and clean in [x.lower() for x in it.get("file_types") or []]:
            explicit.append(it)
            continue
        if clean in _WEAK_PATTERNS:
            ev = weak_evidence(it["name"], it.get("description") or "", clean)
            if ev:
                weak.append((it, ev))

    tier_sort = lambda it: (not it["active"], not it["enabled"], {"project": 0, "user": 1, "builtin": 2}.get(it["source"], 3))
    explicit.sort(key=tier_sort)
    weak.sort(key=lambda pair: tier_sort(pair[0]))
    for it in explicit:
        add_candidate(it, "explicit", "frontmatter file_types 显式声明")
    for it, why in weak:
        add_candidate(it, "weak", why)

    # 2) 项目持久绑定（失效/禁用/被覆盖时绝不自动转移到其他同名或其他候选）
    if b is not None and clean:
        if not b["valid"]:
            st = "disabled" if b["reason_code"] == "binding_disabled" else "unknown"
            base.update({
                "status": st, "reason_code": b["reason_code"], "match_kind": "binding",
                "detail": b["reason_text"] + "（请处理或解除绑定，未自动切换其他技能）",
            })
            if b.get("skill_id"):
                base["skill_id"] = b["skill_id"]
            if b.get("name"):
                base["skill_name"] = b["name"]
            return base
        # 有效绑定：精确对应绑定的条目
        it = by_key.get((b["source"], b["entry"]))
        base["candidates"] = [c for c in base["candidates"] if c["skill_id"] != it["id"]] if it else base["candidates"]
        if it:
            base["candidates"].insert(0, _candidate_public(it, "binding", "当前项目人工绑定"))
        if it is None or not it["enabled"] or not it["active"]:
            base.update({"status": "disabled" if it is not None and not it["enabled"] else "unknown",
                         "reason_code": "binding_inactive", "match_kind": "binding",
                         "detail": "绑定技能当前不可用，未自动切换"})
            return base
        env = env_for(it, False)
        base["env"] = env
        st, dt = _deps_status_and_detail(env, it["name"], "当前项目绑定技能")
        # 人工绑定只有依赖核验通过才算可用；无 requires 的原版技能走基础配方探测
        base.update({"status": st, "detail": dt, "reason_code": "bound", "match_kind": "binding",
                     "skill_name": it["name"], "skill_id": it["id"]})
        return base

    # 3) 显式声明候选（兼容上一阶段 status 语义；禁用的显式项优先看其他启用显式或弱候选）
    enabled_explicit = [x for x in explicit if x["enabled"]]
    if not enabled_explicit and explicit and not weak:
        it = explicit[0]
        base.update({"status": "disabled", "reason_code": "explicit_disabled", "match_kind": "explicit",
                     "detail": f"{it['name']} 技能已禁用", "skill_name": it["name"], "skill_id": it["id"]})
        return base
    if enabled_explicit:
        it = enabled_explicit[0]
        env = env_for(it, True)
        base["env"] = env
        st, dt = _deps_status_and_detail(env, it["name"], "已声明格式支持")
        multi = len([x for x in explicit if x["enabled"] and x["active"]]) > 1
        base.update({"status": st, "detail": dt, "reason_code": "multiple_explicit" if multi else "explicit",
                     "match_kind": "explicit", "skill_name": it["name"], "skill_id": it["id"],
                     "conflict": multi})
        return base

    # 4) 弱匹配候选：legacy status 绝不标 available
    if weak:
        it, why = weak[0]
        base.update({
            "status": "unknown", "reason_code": "weak_candidate", "match_kind": "weak",
            "detail": f"可能支持 {clean.upper()} 的技能：{it['name']}（{why}，未明确声明；可指定或绑定）",
            "skill_name": it["name"], "skill_id": it["id"],
            "conflict": len(weak) > 1,
        })
        if it is None or not it["enabled"]:
            base["reason_code"] = "weak_disabled"
            base["detail"] += "（该技能当前已禁用）"
        return base

    base["detail"] = f"没有技能明确声明支持 .{clean or '?'} 文件，可按普通文件继续发送"
    return base

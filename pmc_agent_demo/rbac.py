"""RBAC 权限校验与角色解析模块。"""

from __future__ import annotations

from pmc_agent_demo.models import UserRole


ROLE_LABELS: dict[UserRole, str] = {
    UserRole.pmc_manager: "计划主管", UserRole.planner_assistant: "跟单员", UserRole.viewer: "只读查看",
}
PERMISSION_LABELS: dict[str, str] = {
    "inspect": "查看齐套巡检", "chat": "使用智能助手", "edit_excel": "修改库存台账与生产工单",
    "inject_event": "录入供应商延期通知", "approve_card": "批准审批单并执行",
    "reject_card": "驳回审批单", "manage_llm": "调整大模型配置", "reset_sandbox": "恢复演示数据",
}


class InvalidRoleError(ValueError):
    """非法角色请求头异常。"""


class PermissionDeniedError(PermissionError):
    """角色无权执行该敏感动作异常。"""

    def __init__(self, role: UserRole, permission: str) -> None:
        self.role = role
        self.permission = permission
        role_cn = ROLE_LABELS.get(role, "当前身份")
        perm_cn = PERMISSION_LABELS.get(permission, "执行该操作")
        hint = "请切换为计划主管后再操作。" if permission in ("approve_card", "reject_card", "manage_llm") else "请切换为跟单员或计划主管后再操作。"
        super().__init__(f"权限不足：当前身份“{role_cn}”无权{perm_cn}，{hint}")


ROLE_PERMISSIONS: dict[UserRole, frozenset[str]] = {
    UserRole.pmc_manager: frozenset(
        {
            "inspect",
            "chat",
            "edit_excel",
            "inject_event",
            "approve_card",
            "reject_card",
            "manage_llm",
            "reset_sandbox",
        }
    ),
    UserRole.planner_assistant: frozenset(
        {
            "inspect",
            "chat",
            "edit_excel",
            "inject_event",
            "reset_sandbox",
        }
    ),
    UserRole.viewer: frozenset({"inspect", "chat"}),
}


def parse_role(raw_role: str | None) -> UserRole:
    """解析请求头中的角色，空值默认为 planner_assistant，非法值抛 InvalidRoleError。"""
    if raw_role is None or not raw_role.strip():
        return UserRole.planner_assistant
    cleaned = raw_role.strip().lower()
    try:
        return UserRole(cleaned)
    except ValueError as exc:
        valid = ", ".join(r.value for r in UserRole)
        raise InvalidRoleError(f"不支持的角色 '{raw_role}'，可选值：{valid}") from exc


def require_permission(role: UserRole, permission: str) -> None:
    """校验当前角色是否拥有指定权限，不满足时抛出 PermissionDeniedError。"""
    allowed = ROLE_PERMISSIONS.get(role, frozenset())
    if permission not in allowed:
        raise PermissionDeniedError(role, permission)

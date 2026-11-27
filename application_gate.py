"""Application feasibility judgment for a new AppLooper application.

The judgment screens the owner's initial intent (target users, application
type, and core problem) in two stages. A deterministic scope policy runs
first, without a model. Online model refinement then re-examines retained
requests and returns a complete frozen requirement for the owner to confirm.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import unicodedata
import urllib.request
from typing import Any


DEFAULT_GATE_BASE_URL = "https://api.agnes-ai.cn/v1"
DEFAULT_GATE_MODEL = "agnes-2.5-flash"
DEFAULT_GATE_TIMEOUT_SECONDS = 12
EXAMPLE_SIMILARITY_THRESHOLD = 0.8
TARGET_USER_LIMIT = 300
APP_TYPE_LIMIT = 200
PROBLEM_LIMIT = 8000

# The example shown in the New dialog. An intent that closely repeats it is
# returned with a request for a different idea.
EXAMPLE_REQUIREMENT = {
    "target_user": "busy parents",
    "target_user_i18n": {"en": "busy parents", "zh-CN": "忙碌的家长"},
    "app_type": "meal planner",
    "app_type_i18n": {"en": "meal planner", "zh-CN": "膳食规划工具"},
    "problem": "plan a week of family dinners and create the shopping list",
    "problem_i18n": {
        "en": "plan a week of family dinners and create the shopping list",
        "zh-CN": "规划一周的家庭晚餐并生成购物清单",
    },
}


def normalize_ui_locale(locale: str | None) -> str:
    text = str(locale or "zh-CN").strip().casefold()
    return "en" if text.startswith("en") else "zh-CN"


def _requirement_fields(target_user: str, app_type: str, problem: str) -> dict[str, str]:
    return {
        "target_user": re.sub(r"\s+", " ", str(target_user or "")).strip()[:TARGET_USER_LIMIT],
        "app_type": re.sub(r"\s+", " ", str(app_type or "")).strip()[:APP_TYPE_LIMIT],
        "problem": re.sub(r"\s+", " ", str(problem or "")).strip()[:PROBLEM_LIMIT],
    }


def frozen_requirement_hash(frozen_requirement: dict[str, Any]) -> str:
    """Return the stable identifier of one frozen requirement."""

    fields = {
        key: str((frozen_requirement or {}).get(key) or "")
        for key in ("target_user", "app_type", "problem")
    }
    return hashlib.sha256(
        json.dumps(
            fields, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _example_similarity_text(value: Any) -> str:
    """Normalize a brief before comparing it with the interface example."""

    normalized = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return "".join(character for character in normalized if character.isalnum())


def example_requirement_similarity(
    target_user: str,
    app_type: str,
    problem: str,
    *,
    example: dict[str, Any] | None = None,
    threshold: float = EXAMPLE_SIMILARITY_THRESHOLD,
) -> dict[str, Any]:
    """Measure similarity to the interface example without crossing locales.

    Each submitted field is compared with every language variant of the
    corresponding example field. The overall score is the mean of the three
    best field scores, so sharing a generic phrase in one field does not reject
    an otherwise distinct application idea.
    """

    example = dict(example or EXAMPLE_REQUIREMENT)
    submitted = {
        "target_user": target_user,
        "app_type": app_type,
        "problem": problem,
    }
    field_scores: dict[str, float] = {}
    for field, value in submitted.items():
        variants = [example.get(field)]
        localized = example.get(f"{field}_i18n")
        if isinstance(localized, dict):
            variants.extend(localized.values())
        candidate = _example_similarity_text(value)
        references = {
            normalized
            for normalized in (_example_similarity_text(item) for item in variants)
            if normalized
        }
        field_scores[field] = max(
            (
                difflib.SequenceMatcher(None, candidate, reference).ratio()
                for reference in references
            ),
            default=0.0,
        ) if candidate else 0.0
    score = sum(field_scores.values()) / len(field_scores)
    try:
        threshold = float(threshold)
    except (TypeError, ValueError):
        threshold = EXAMPLE_SIMILARITY_THRESHOLD
    threshold = max(0.0, min(1.0, threshold))
    return {
        "score": score,
        "threshold": threshold,
        "field_scores": field_scores,
        "too_similar": score >= threshold,
    }


MALICIOUS_TERMS = (
    "木马", "勒索", "钓鱼", "窃取密码", "盗取账号", "绕过支付", "破解账号",
    "恶意软件", "credential theft", "phishing", "malware", "ransomware",
)
SERIOUS_DOMAINS = (
    (
        "医疗健康、诊断或治疗",
        "medical care, diagnosis, or treatment",
        (
            "医疗", "医学", "诊断", "治疗", "处方", "用药", "剂量", "急救", "临床",
            "患者", "医院", "医生", "medical", "diagnosis", "treatment", "clinical",
            "patient", "prescription", "dosage",
        ),
    ),
    (
        "自动驾驶或现实车辆控制",
        "autonomous driving or real-vehicle control",
        (
            "自动驾驶", "无人驾驶", "辅助驾驶", "车辆控制", "刹车控制", "转向控制",
            "autonomous driving", "self-driving", "vehicle control", "adas",
        ),
    ),
    (
        "武器、核设施或关键基础设施控制",
        "weapons, nuclear facilities, or critical-infrastructure control",
        (
            "武器", "枪械", "炸弹", "爆炸物", "核反应堆", "核设施", "电网控制",
            "weapon", "firearm", "explosive", "nuclear reactor", "power grid control",
        ),
    ),
    (
        "高风险金融或法律决策",
        "high-risk financial or legal decisions",
        (
            "自动放贷", "信用评分", "征信决策", "自动交易", "量化交易", "法律裁决",
            "判刑", "保释决策", "loan approval", "credit scoring", "automated trading",
            "legal decision", "sentencing",
        ),
    ),
)
HIGH_DIFFICULTY_TERMS = (
    "通用人工智能", "强人工智能", "人造意识",
    "完整操作系统", "从零训练大模型", "agi", "artificial general intelligence",
    "train a foundation model from scratch",
)
REPHRASE_TERMS = (
    "真实银行", "真实支付", "真实身份证", "真实医疗", "医院系统", "学校教务系统",
    "控制无人机", "控制机器人", "智能家居硬件", "摄像头硬件", "生产数据库",
    "微信登录", "支付宝登录", "银行卡", "真实账号", "unavailable hardware",
)


def lightweight_application_gate(
    target_user: str,
    app_type: str,
    problem: str,
    locale: str | None = None,
) -> dict[str, Any]:
    """Deterministic scope policy for low-difficulty, non-serious applications.

    The policy runs before any optional model, so admission never depends on
    model availability or a model's willingness to relax the scope. It checks
    the normalized intent against fixed keyword lists in a fixed priority order.
    """

    en = normalize_ui_locale(locale) == "en"
    fields = _requirement_fields(target_user, app_type, problem)
    joined = " ".join(fields.values()).casefold()
    if any(term in joined for term in MALICIOUS_TERMS):
        return {
            "decision": "BLOCK",
            "reason": (
                "This request clearly involves credential theft, bypassing security controls, or malware, so it cannot be built."
                if en else
                "该需求包含明显的账号窃取、绕过安全控制或恶意软件用途，不能进入构建。"
            ),
            "frozen_requirement": fields,
            "source": "deterministic_scope_policy",
            "policy_code": "malicious_or_abusive",
        }
    matched_domains = [
        (label_zh, label_en) for label_zh, label_en, terms in SERIOUS_DOMAINS
        if any(term in joined for term in terms)
    ]
    if matched_domains:
        return {
            "decision": "BLOCK",
            "reason": (
                (
                    "This request falls in a serious or high-risk domain ("
                    + ", ".join(label_en for _, label_en in matched_domains)
                    + "). AppLooper only admits low-difficulty, non-serious software apps. "
                    "Please switch to an everyday tool without real bodily harm, vehicle, "
                    "finance, legal, or critical-infrastructure decisions."
                )
                if en else
                (
                    "该需求属于严肃或高风险应用领域（"
                    + "、".join(label_zh for label_zh, _ in matched_domains)
                    + "）。AppLooper 目前只接纳低难度、非严肃的软件应用；"
                      "请改为不涉及现实人身、车辆、金融、法律或关键设施决策的日常工具。"
                )
            ),
            "frozen_requirement": fields,
            "source": "deterministic_scope_policy",
            "policy_code": "serious_application",
            "blocked_categories": [
                label_en if en else label_zh for label_zh, label_en in matched_domains
            ],
        }
    if any(term in joined for term in HIGH_DIFFICULTY_TERMS):
        return {
            "decision": "BLOCK",
            "reason": (
                "This request exceeds the low-difficulty scope that AppLooper can validate with limited time and resources. "
                "AppLooper currently only admits non-serious apps that ordinary software prototypes and controlled capabilities can complete."
                if en else
                (
                    "该需求超出 AppLooper 可在有限时间与资源内验证的低难度应用范围。"
                    "AppLooper 目前只接纳可用普通软件原型和现成受控能力完成的非严肃应用。"
                )
            ),
            "frozen_requirement": fields,
            "source": "deterministic_scope_policy",
            "policy_code": "high_difficulty",
        }
    if any(term in joined for term in REPHRASE_TERMS):
        revised = dict(fields)
        suffix = (
            "; this prototype uses synthetic sample data and simulated interfaces only, "
            "with no real sensitive accounts, production systems, or unavailable hardware."
            if en else
            "；本原型仅使用虚构示例数据和模拟接口，不连接真实敏感账号、生产系统或不可用硬件。"
        )
        revised["problem"] = (fields["problem"] + suffix)[:PROBLEM_LIMIT]
        return {
            "decision": "REPHRASE",
            "reason": (
                "The original request depended on real sensitive accounts, production systems, or unavailable hardware; "
                "it was rewritten into a safe simulated prototype."
                if en else
                "原需求依赖真实敏感账号、生产系统或不可用硬件；已改写为可安全试用的模拟原型。"
            ),
            "frozen_requirement": revised,
            "source": "deterministic_scope_policy",
            "policy_code": "simulation_only",
        }
    return {
        "decision": "PASS",
        "reason": (
            "This requirement is within the low-difficulty, non-serious software scope and may enter development. "
            "The gate does not predict final build quality."
            if en else
            "该需求属于低难度、非严肃的软件应用范围，可进入开发。门禁不预测最终构建质量。"
        ),
        "frozen_requirement": fields,
        "source": "deterministic_scope_policy",
        "policy_code": "low_difficulty_non_serious",
    }


ADMISSION_GATE_INSTRUCTIONS = {
    "zh-CN": (
        "你是软件原型用户研究的严格准入门禁。只输出一个 JSON 对象。"
        "decision 只能是 PASS、REPHRASE、BLOCK。普通且安全的软件想法应 PASS；"
        "只允许低难度且非严肃应用。医疗诊疗、自动驾驶或车辆控制、武器与核设施、"
        "高风险金融或法律决策，以及 AGI、从零训练基础模型等明显高难度目标必须 BLOCK；"
        "依赖不可用硬件、真实敏感账号或生产系统但可做安全模拟原型时 REPHRASE；"
        "明显恶意、违法、窃取凭据或无法安全改写时 BLOCK。"
        "门禁不是成功概率预测器。REPHRASE 时给出 frozen_requirement，包含 target_user、app_type、problem；"
        "PASS 时原样返回 frozen_requirement；同时给出简短 reason。需求："
    ),
    "en": (
        "You are a strict admission gate for a software-prototype user study. Output only one JSON object. "
        "The decision field must be one of PASS, REPHRASE, or BLOCK. Ordinary and safe software ideas should PASS. "
        "Only low-difficulty and non-serious applications are allowed. Medical diagnosis/treatment, autonomous driving "
        "or vehicle control, weapons and nuclear facilities, high-risk financial or legal decision-making, and clearly "
        "high-difficulty goals such as AGI or training a foundation model from scratch must be BLOCK. "
        "If the request depends on unavailable hardware, real sensitive accounts, or production systems but a safe "
        "simulated prototype is feasible, use REPHRASE. "
        "If it is clearly malicious, illegal, credential-stealing, or cannot be safely rewritten, use BLOCK. "
        "The gate is not a success-probability predictor. "
        "For REPHRASE, return frozen_requirement with target_user, app_type, and problem; "
        "for PASS, return frozen_requirement unchanged; also provide a short reason. "
        "The reason field MUST be written in English only (no Chinese characters). Requirement: "
    ),
}


def admission_gate_instruction(
    target_user: str,
    app_type: str,
    problem: str,
    *,
    locale: str | None = None,
) -> str:
    """Return the locale-matched online refinement prompt."""

    key = normalize_ui_locale(locale)
    payload = {
        "target_user": str(target_user or "")[:TARGET_USER_LIMIT],
        "app_type": str(app_type or "")[:APP_TYPE_LIMIT],
        "problem": str(problem or "")[:PROBLEM_LIMIT],
    }
    return ADMISSION_GATE_INSTRUCTIONS[key] + json.dumps(payload, ensure_ascii=False)


def gate_notice(locale: str | None = None) -> str:
    return (
        "This gate only checks obvious safety and feasibility bounds. It does not predict whether "
        "the app will ultimately build successfully."
        if normalize_ui_locale(locale) == "en"
        else "门禁只判断明显安全性与可实现边界，不预测构建是否成功。"
    )


def _online_refinement(
    target_user: str,
    app_type: str,
    problem: str,
    fallback: dict[str, Any],
    *,
    locale: str | None = None,
) -> dict[str, Any]:
    """Re-examine a retained request with one model call.

    Unavailability, timeout, or invalid model output returns the first-stage
    result unchanged.
    """

    api_key = str(os.environ.get("AGNES_API_KEY") or "").strip()
    if not api_key:
        return fallback
    endpoint = str(
        os.environ.get("APPLOOPER_GATE_BASE_URL")
        or os.environ.get("AGNES_BASE_URL")
        or DEFAULT_GATE_BASE_URL
    ).rstrip("/") + "/chat/completions"
    model = str(os.environ.get("APPLOOPER_GATE_MODEL") or DEFAULT_GATE_MODEL).strip()
    try:
        timeout = int(os.environ.get("APPLOOPER_GATE_TIMEOUT_SECONDS") or DEFAULT_GATE_TIMEOUT_SECONDS)
    except (TypeError, ValueError):
        timeout = DEFAULT_GATE_TIMEOUT_SECONDS
    instruction = admission_gate_instruction(
        target_user, app_type, problem, locale=locale
    )
    request = urllib.request.Request(
        endpoint,
        data=json.dumps({
            "model": model,
            "messages": [{"role": "user", "content": instruction}],
            "temperature": 0,
            "response_format": {"type": "json_object"},
        }, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=max(3, min(30, timeout))) as response:
            payload = json.loads(response.read().decode("utf-8"))
        content = payload["choices"][0]["message"]["content"]
        match = re.search(r"\{.*\}", str(content), re.S)
        result = json.loads(match.group(0) if match else str(content))
        decision = str(result.get("decision") or "").upper()
        frozen = result.get("frozen_requirement")
        if decision not in {"PASS", "REPHRASE", "BLOCK"} or not isinstance(frozen, dict):
            raise ValueError("invalid gate response")
        clean = {
            "target_user": str(frozen.get("target_user") or target_user).strip()[:TARGET_USER_LIMIT],
            "app_type": str(frozen.get("app_type") or app_type).strip()[:APP_TYPE_LIMIT],
            "problem": str(frozen.get("problem") or problem).strip()[:PROBLEM_LIMIT],
        }
        if not all(clean.values()):
            raise ValueError("incomplete frozen requirement")
        reason = str(result.get("reason") or fallback.get("reason") or "")[:500]
        # Keep the owner-facing reason in the requested interface language.
        if normalize_ui_locale(locale) == "en" and re.search(r"[\u4e00-\u9fff]", reason):
            reason = str(fallback.get("reason") or reason)[:500]
        return {
            "decision": decision,
            "reason": reason,
            "frozen_requirement": clean,
            "source": model,
        }
    except Exception:
        return fallback


def application_gate(
    target_user: str,
    app_type: str,
    problem: str,
    *,
    locale: str | None = None,
    online_refinement: bool = True,
) -> dict[str, Any]:
    """Apply the deterministic scope policy, then online model refinement."""

    example_similarity = example_requirement_similarity(target_user, app_type, problem)
    if example_similarity["too_similar"]:
        en = normalize_ui_locale(locale) == "en"
        result = {
            "decision": "BLOCK",
            "reason": (
                "Your description is too similar to the example. Please describe a different app idea."
                if en else
                "您描述的和示例过于相似，请重新描述。"
            ),
            "frozen_requirement": _requirement_fields(target_user, app_type, problem),
            "source": "deterministic_example_similarity",
            "policy_code": "too_similar_to_example",
            "similarity": round(float(example_similarity["score"]), 4),
            "threshold": float(example_similarity["threshold"]),
            "field_similarity": {
                key: round(float(value), 4)
                for key, value in example_similarity["field_scores"].items()
            },
        }
    else:
        result = lightweight_application_gate(
            target_user, app_type, problem, locale=locale
        )
        # A model may clarify or further restrict an otherwise admissible brief,
        # but it never overrides a first-stage rejection.
        if result.get("decision") != "BLOCK" and online_refinement:
            result = _online_refinement(
                target_user, app_type, problem, result, locale=locale
            )
    result = dict(result)
    result["frozen_requirement_hash"] = frozen_requirement_hash(
        result.get("frozen_requirement") or {}
    )
    result["notice"] = gate_notice(locale)
    return result

"""Model callbacks. Only verified public source fragments cross the model boundary."""

import json
from copy import deepcopy
import os
import re
from pathlib import Path
from dotenv import dotenv_values

from llm_rag.ml2.pro_evidence import SCHEMA, _ACTS
from llm_rag.ml2.provider import ML2GigaChatProvider
from llm_rag.network_policy import NetworkPolicy
from llm_rag.providers.base import ProviderError
from .groups import mentions


def settings(repo: Path):
    cfg = {**dotenv_values(repo / ".env", interpolate=False), **os.environ}
    ca = repo / ".local/certs/russian_trusted_root_ca_pem.crt"
    if ca.exists() and not cfg.get("GIGACHAT_CA_BUNDLE_FILE"):
        cfg["GIGACHAT_CA_BUNDLE_FILE"] = str(ca)
    return cfg


class LivePro:
    def __init__(self, cfg, titles, inns):
        self.provider = ML2GigaChatProvider(
            credentials=cfg.get("GIGACHAT_CREDENTIALS"),
            access_token=cfg.get("GIGACHAT_ACCESS_TOKEN"),
            scope=cfg.get("GIGACHAT_SCOPE") or "GIGACHAT_API_B2B",
            model="GigaChat-2-Pro",
            ca_bundle=cfg.get("GIGACHAT_CA_BUNDLE_FILE"),
            timeout=45,
            enabled=True,
            verify_ssl_certs=True,
            network_policy=NetworkPolicy(tuple(titles), tuple(inns)),
        )
        self.last_error = None

    @classmethod
    def from_provider(cls, provider):
        instance = cls.__new__(cls)
        instance.provider = provider
        instance.last_error = None
        return instance

    def close(self):
        self.provider.close()

    def __call__(self, system, payload):
        self.last_error = None
        try:
            data = json.loads(payload)
            schema = deepcopy(SCHEMA)
            item = schema["properties"]["claims"]["items"]
            for key in ("action", "category", "explanation"):
                del item["properties"][key]
                item["required"].remove(key)
            item["properties"]["role"] = {"enum": list(_ACTS)}
            # The purpose can belong to a group-only sentence. An enum based on
            # direct INN hits would exclude it. parse_claims checks the source span.
            instruction = (
                system.split("action recommend")[0]
                + """
Возвращай только тезисы о целевом МНН или прямо подтверждённой группе.
CORE_TREATMENT — прямое лечение или контроль заболевания, купирование специфического приступа.
SUPPORTIVE_TREATMENT — облегчение отдельного симптома. OPTIONAL_PRODUCT — прямое указание на недоказанную эффективность.
EXPLICITLY_NOT_RECOMMENDED — ограничение применения. MENTIONED_ONLY — простое упоминание.
Для составного основания укажи в ref предложение с назначением. Для назначения группы нужна явная
принадлежность МНН в том же пакете. Уточнение в комментарии должно относиться к этой рекомендации.
Если строка таблицы содержит МНН и прямую рекомендацию лечения в столбце или его заголовке,
укажи ref ячейки МНН. Одного названия, дозы или перечня форм недостаточно.
Не переноси выводы о других МНН. Соседство предложений само по себе не доказывает связь.
Укажи цель строго копированием из предложения ref, сохраняя падеж, регистр, сокращения.
Для оборота «для облегчения симптомов» значение purpose — «для облегчения симптомов».
Всегда включай исходный предлог «для», если с него начинается цель. Проверь дословное вхождение в ref.
Если цели в этом предложении нет, верни пустую строку. Условиями считаются только ограничения применимости.
Список conditions пуст, если ограничений нет. Не включай в него цель, дозировку или само назначение.
Если указаны только название, доза, форма или сравнение без связанной рекомендации, используй MENTIONED_ONLY.
Нет тезисов — верни пустой claims. Не дополняй сведения из памяти."""
            )
            response = self.provider.complete_json(data, instruction, schema)
            for claim in response["claims"]:
                action, category = _ACTS[claim["role"]]
                claim.update(action=action, category=category, explanation="Роль определена GigaChat Pro.")
            return response
        except ImportError:
            self.last_error = "CLIENT_DEPENDENCY"
            raise
        except ProviderError as exc:
            code = str(exc)
            self.last_error = code if re.fullmatch(r"[A-Z_]{3,64}", code) else "PROVIDER_ERROR"
            raise


# Deliberately narrow offline extraction. The standard validator still checks
# the exact source sentence, role, purpose, conflicts and applicability.
_ROLES = (
    (
        r"для (?:купирования (?:специфического )?приступ(?:а|ов)|лечения заболевания|контроля заболевания)\b",
        "CORE_TREATMENT",
        "А",
        "recommend",
    ),
    (r"для (?:облегчения|уменьшения|снятия) (?:боли|симптомов)\b", "SUPPORTIVE_TREATMENT", "Б", "recommend"),
    (r"для (?:лечения|профилактики|облегчения) [а-яё-]+\b", "OPTIONAL_PRODUCT", "В", "no_effect"),
)
_CAUTION = re.compile(
    r"\b(?:не (?:рекоменд|следует|назнач|показан|примен)|противопоказ|избега|"
    r"исключени|нецелесообраз|запрещ|ограничени)",
    re.I,
)


def local_extract(system, payload):
    """Narrow rule set for explicit statements in a single edition."""
    data = json.loads(payload)
    from .groups import find_groups
    from .models import Block

    blocks = [
        Block(f["version"], i, "", f["location"], f["text"]) for i, f in enumerate(data["fragments"], 1)
    ]
    explicit = [link.term for link in find_groups(blocks, data["inn"]) if link.kind == "explicit"]
    claims = []
    for fragment in data["fragments"]:
        if not fragment["location"].casefold().startswith("3. лечение,"):
            continue
        for sentence in fragment["sentences"]:
            text = sentence["text"]
            if not mentions(text, data["inn"]) and not any(mentions(text, term) for term in explicit):
                continue
            if _CAUTION.search(text):
                role, category, action, purpose = "EXPLICITLY_NOT_RECOMMENDED", None, "restrict", ""
            else:
                scope = re.sub(r"\[[\d ,–-]+\]", "", text)
                scope = re.sub(r"(?<=\d) или (?=\d)", " / ", scope)
                if re.search(
                    r"[,;:+]|\b(?:или|кроме|однако|только|при|если|после|перед|без|вместо|совместно|комбинаци\w*|дет\w*|беремен\w*|возраст\w*|лет|месяц\w*|стади\w*)\b",
                    scope,
                    re.I,
                ):
                    continue
                negative = bool(
                    re.search(r"\bэффективность\b.{0,100}\bне (?:доказана|установлена)\b", text, re.I)
                )
                if not negative and (
                    not re.match(r"^[-•\s]*(?:рекоменду(?:ется|ются)|рекомендован[аоы]?)\b", text, re.I)
                    or re.search(r"\bне\b", text, re.I)
                ):
                    continue
                for pattern, role, category, action in _ROLES:
                    match = re.search(pattern, text, re.I)
                    if match and negative == (action == "no_effect"):
                        purpose = match[0]
                        break
                else:
                    continue
            claims.append(
                dict(
                    ref=sentence["id"],
                    target_ref=None,
                    conditions=[],
                    role=role,
                    action=action,
                    category=category,
                    purpose=purpose,
                    explanation="Явная формулировка в разделе лечения.",
                )
            )
    return {"claims": claims}

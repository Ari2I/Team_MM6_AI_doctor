"""Workbook to traceable decisions. Only approved dictionary terms enter Pro."""

from dataclasses import asdict, dataclass
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re

from llm_rag.integration_excel import read_integration_card
from llm_rag.ml2.official import parse_passport_codes, POPULATIONS
from llm_rag.ml2.registry import RegistryIndex, RegistrySnapshot
from .engines import LivePro, local_extract
from .indexer import prepare
from .diagnosis import coding_aliases, match_title
from .diagnosis_context import parse_diagnosis
from .diagnosis_review import review_candidate
from .pro import evaluate, select_packets
from .applicability import review_conditions
from .retriever import retrieve


@dataclass(frozen=True)
class Edition:
    key: str
    title: str
    codes: tuple[str, ...]
    population: str
    active: bool
    digest: str
    path: Path

    @property
    def url(self):
        return "https://cr.minzdrav.gov.ru/preview-cr/" + self.key


def catalog(folder):
    """Use only the public snapshot manifest. Check the original file, not just its name."""
    entries = json.loads((folder / "manifest.json").read_text(encoding="utf-8-sig"))
    result = {}
    for entry in entries:
        key = entry.get("edition")
        if not key:
            continue
        if not re.fullmatch(r"\d+_\d+", key) or key in result:
            raise ValueError("Некорректный ID редакции в manifest.json")
        path = folder / (key + ".raw.json")
        data = path.read_bytes()
        digest = sha256(data).hexdigest()
        if digest != entry["source_sha256"]:
            raise ValueError(f"Контрольная сумма редакции {key} изменилась")
        raw = json.loads(data)
        if raw["id"] != key:
            raise ValueError("ID редакции отличается от имени файла")
        population = POPULATIONS[int(raw["adult"]) + 2 * int(raw["child"])]
        result[key] = Edition(
            key,
            raw["name"].strip(),
            parse_passport_codes(raw["mkb"]),
            population,
            raw["status"] == 0 and raw["apply_status"] == "Применяется",
            digest,
            path,
        )
    if not result:
        raise ValueError("Каталог редакций пуст")
    return result


def choose(diagnosis, editions):
    code = diagnosis.icd10
    if not code:
        return None, "ICD_MISSING"
    pinned = diagnosis.recommendation_edition
    if pinned and pinned not in editions:
        return None, "EDITION_MISSING"
    candidates = [
        e
        for e in editions.values()
        if (not pinned or e.key == pinned) and {code, code.split(".")[0]}.intersection(e.codes)
    ]
    if not candidates:
        return None, "ICD_MISMATCH" if pinned else "EDITION_MISSING"
    active = [e for e in candidates if e.active]
    if not active:
        return candidates[0] if len(candidates) == 1 else None, "EDITION_EXCLUDED"
    group = diagnosis.conditions.recommendation_population
    choices = [
        e
        for e in active
        if (group.casefold() in e.population.casefold() if group else e.population == "Взрослые, дети")
    ]
    if not choices or (not group and len(choices) != len(active)):
        return None, "AGE_MISMATCH" if group else "AGE_MISSING"
    if len(choices) != 1:
        return None, "AMBIGUOUS"
    selected = choices[0]
    # Do not let a conflicting explicit title silently override the code.
    name = diagnosis.name.split(";", 1)[0].strip().casefold()
    known = {e.key for e in editions.values() if e.title.casefold() == name}
    if known and selected.key not in known:
        return None, "ICD_MISMATCH"
    return selected, None


MESSAGES = {
    "NEEDS_REVIEW": "Сверьте уточнения и отрицания в диагнозе с условиями применения в КР.",
    "DIAGNOSIS_MISMATCH": "Сверьте название диагноза, код МКБ и редакцию КР. Уточнения укажите в отдельных полях.",
    "ICD_MISSING": "Уточнить код МКБ-10.",
    "ICD_MISMATCH": "Сверить диагноз, код МКБ-10 и выбранную редакцию.",
    "EDITION_MISSING": "В локальном каталоге нет подходящей редакции КР.",
    "EDITION_EXCLUDED": "Статус редакции в снимке не допускает её использование.",
    "AGE_MISSING": "Для выбора редакции нужен возраст или возрастная группа.",
    "AGE_MISMATCH": "Возрастная группа не соответствует редакции КР.",
    "AMBIGUOUS": "Подходит несколько редакций. Уточнить редакцию в заявке.",
    "INN_UNRESOLVED": "Не удалось однозначно определить МНН по ГРЛС. Сверить название и форму.",
    "MULTI_INGREDIENT": "Комбинированный состав требует отдельной проверки.",
    "UNLINKED": "В листе «Связи» для покупки не указан диагноз.",
    "NO_MENTION": "В доступном тексте выбранной КР упоминание МНН не найдено.",
    "NO_EVIDENCE": "Препарат упомянут, но применимая роль не подтверждена.",
    "SOURCE_ERROR": "Не удалось проверить источник или поисковый индекс.",
    "PROVIDER_ERROR": "Нет полного ответа GigaChat Pro. Повторить проверку.",
    "REVIEW_LIMIT": "Полный контекст превышает лимит. Нужна ручная проверка.",
}


def facts(diagnosis):
    c = diagnosis.conditions
    fields = dict(
        diagnosis=diagnosis.name,
        age=c.age_years,
        age_group=c.recommendation_population,
        severity=c.severity,
        purpose=c.purpose,
        pregnant=c.pregnant,
    )
    return {k: str(v) for k, v in fields.items() if v is not None} | {
        "source." + k: v for k, v in c.source_cells.items()
    }


def stop(row, status, reason=None):
    row.update(status=status, category=None, reason=reason or MESSAGES[status])
    return row


class Application:
    def __init__(
        self, index, folder, registry, embedder=None, *, cfg=None, max_packets=4, vector_cfg=None, cache=None
    ):
        self.index = index
        self.editions = catalog(folder)
        self.registry = RegistryIndex(RegistrySnapshot.load(registry))
        self.embedder = embedder
        self.vector_cfg = vector_cfg
        self.cache = cache
        self.max_packets = max_packets
        self.ready = set()
        self.engine = "GigaChat-2-Pro" if cfg is not None else "Локальные правила"
        self.live = (
            LivePro(
                cfg,
                [e.title for e in self.editions.values() if e.active],
                {r.mnn for r in self.registry.snapshot.registrations if r.mnn},
            )
            if cfg is not None
            else None
        )

    def close(self):
        if self.live:
            self.live.close()

    def pair(self, item, diagnosis):
        row = dict(
            item=item.item_id,
            purchase=item.name,
            amount=str(item.amount) if item.amount is not None else None,
            currency=item.currency,
            diagnosis_id=diagnosis.diagnosis_id if diagnosis else None,
            diagnosis=diagnosis.name if diagnosis else "",
            icd=diagnosis.icd10 if diagnosis else None,
            inn=None,
            edition=None,
            evidence=[],
            candidates=[],
            groups=[],
            packets=0,
            mentions=0,
        )
        resolved = self.registry.resolve(item.name, item.dosage)
        row["inn"] = resolved.mnn
        row["registry_refs"] = [
            dict(
                registration=entry.registration,
                location=entry.source.location,
                url=entry.source.url,
                version=entry.source.version,
            )
            for entry in resolved.registrations[:3]
        ]
        if not diagnosis:
            return stop(row, "UNLINKED")
        if not resolved.mnn:
            return stop(row, "INN_UNRESOLVED")
        if "+" in resolved.mnn or "/" in resolved.mnn:
            return stop(row, "MULTI_INGREDIENT")
        edition, issue = choose(diagnosis, self.editions)
        if edition:
            row.update(
                edition=edition.key, title=edition.title, url=edition.url, source_sha256=edition.digest
            )
        if issue:
            return stop(row, issue)
        if edition.key not in self.ready:
            prepared = prepare(self.index, edition.path, self.embedder, expected_sha256=edition.digest)
            if not prepared["eligible"]:
                return stop(row, "SOURCE_ERROR")
            self.ready.add(edition.key)
        manual = False
        if not match_title(diagnosis, edition):
            aliases = tuple(coding_aliases(self.index.blocks(edition.key), edition))
            if not match_title(diagnosis, edition, aliases):
                if not parse_diagnosis(diagnosis, edition, aliases) and not review_candidate(
                    diagnosis, edition, aliases
                ):
                    return stop(row, "DIAGNOSIS_MISMATCH")
                manual = True
        embedder = self.embedder
        if manual:
            retrieval = retrieve(self.index, edition.key, resolved.mnn, extra=0)
        elif self.vector_cfg is not None:
            from .vectors import public_encoder
            from .groups import mentions
            from llm_rag.embeddings import EmbeddingError

            blocks = self.index.blocks(edition.key)
            if not any(mentions(b.search_text or b.text, resolved.mnn) for b in blocks):
                return stop(row, "NO_MENTION")
            try:
                embedder = public_encoder(
                    self.vector_cfg,
                    blocks,
                    resolved.mnn,
                    self.cache / (edition.key + ".json") if self.cache else None,
                )
                prepare(self.index, edition.path, embedder, expected_sha256=edition.digest)
                retrieval = retrieve(self.index, edition.key, resolved.mnn, embedder)
            except EmbeddingError:
                return stop(
                    row, "SOURCE_ERROR", "Эмбеддинги GigaChat недоступны. Повторите в режиме lsa или fts."
                )
        else:
            retrieval = retrieve(self.index, edition.key, resolved.mnn, embedder)
        if retrieval.status != "CANDIDATES":
            return stop(row, "NO_MENTION" if retrieval.status == "NO_MENTION" else "SOURCE_ERROR")
        row.update(
            mentions=retrieval.direct_count,
            groups=[asdict(g) for g in retrieval.groups],
            hit_count=len(retrieval.hits),
            fingerprint=retrieval.fingerprint,
        )
        local = facts(diagnosis)
        retrieval, packets = select_packets(retrieval, edition.title, local, self.max_packets, manual=manual)
        row.update(packets=len(packets), deferred=list(retrieval.deferred), aliases=dict(retrieval.aliases))
        row["candidates"] = [
            dict(
                location=h.block.locator,
                quote=h.block.text,
                context=h.block.context,
                kind=h.reason,
                caution=h.caution,
                ordinal=h.block.ordinal,
                checks=[dict(ordinal=i, field=field, status=status) for i, field, status in h.checks],
                related=[dict(ordinal=b.ordinal, location=b.locator, quote=b.text) for b in h.related],
            )
            for h in retrieval.hits
        ]
        if retrieval.review_only:
            status = "REVIEW_LIMIT" if retrieval.deferred else "NEEDS_REVIEW"
            return stop(row, status, MESSAGES[status] + review_conditions(retrieval))
        result = evaluate(
            retrieval,
            edition.title,
            self.live or local_extract,
            context={k: v for k, v in local.items() if k != "diagnosis"},
            local_diagnosis=diagnosis.name,
            prepared=packets,
            max_packets=self.max_packets,
        )
        row["evidence"] = [dict(quote=c.quote, location=c.location) for c in result.citations]
        row["grounds"] = list(result.grounds)
        row["policy"] = result.policy_version
        row["role"] = result.assessment
        if self.live and result.status == "PROVIDER_ERROR":
            row["error_code"] = self.live.last_error
        if result.proposed_category:
            row.update(
                status=str(result.status), category=result.proposed_category, reason=result.review_reason
            )
            return row
        reason = result.review_reason if result.status == "NEEDS_REVIEW" else MESSAGES.get(result.status)
        return stop(row, str(result.status), reason or result.review_reason)

    def run(self, path):
        request = read_integration_card(path)
        diagnoses = {d.diagnosis_id: d for d in request.diagnoses}
        links = {}
        for link in request.links:
            links.setdefault(link.item_id, []).append(diagnoses[link.diagnosis_id])
        rows = []
        totals = {}
        for item in request.purchases:
            if item.amount is not None and item.currency:
                totals[item.currency] = totals.get(item.currency, Decimal(0)) + item.amount
            for diagnosis in links.get(item.item_id, [None]):
                rows.append(self.pair(item, diagnosis))
        return dict(
            schema_version="clinical-rag.1",
            request_id=request.request_id,
            engine=self.engine,
            registry=self.registry.snapshot.version,
            mode="GigaChat Embeddings"
            if self.vector_cfg is not None
            else (self.embedder.model_id if self.embedder else "fts"),
            purchases=len(request.purchases),
            rows=rows,
            totals={c: str(t) for c, t in totals.items()},
        )

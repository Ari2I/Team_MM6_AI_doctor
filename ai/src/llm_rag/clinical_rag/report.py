"""Static local report. No external resources or scripts."""

import json
from html import escape
from pathlib import Path


_PROOF_LABELS = {
    "COMMENT": "Рекомендация и связанный комментарий",
    "GROUP": "Назначение группы и подтверждение состава",
    "TABLE": "Рекомендация в строке таблицы",
}


_APPLICABILITY = {
    "MET": "распознанные условия выполнены",
    "UNKNOWN": "не хватает данных",
    "NOT_MET": "условия не выполнены",
    "CONFLICT": "условия противоречат друг другу",
}


_REVIEW = {
    "REFERENCE_ROW": "Строка таблицы доступна для сверки. Роль в лечении по ней не подтверждена.",
    "INCOMPLETE_TABLE": "Проверить строку и заголовки таблицы. Однозначная рекомендация не подтверждена.",
    "AMBIGUOUS_EVIDENCE": "Найдено несколько вариантов связи цитат. Сверить применимые условия.",
    "ROLE_MISMATCH": "Категория, действие и роль в ответе модели не согласованы.",
    "INVALID_PURPOSE": "Сверить цель назначения с дословной формулировкой в КР.",
    "NO_ACTION": "В цитате не распознано назначение. Сверить контекст рекомендации.",
    "NON_THERAPEUTIC_CONTEXT": "Сверить, описывает ли цитата назначение или наблюдение и исследование.",
    "AMBIGUOUS_ROLE": "Уточнить роль симптоматической терапии первой линии.",
    "UNLINKED_CLAUSE": "Проверить, относятся ли действие и МНН к одной части предложения.",
    "UNVERIFIED_STRUCTURE": "Сверить, входит ли МНН в назначение с учётом исключений и условий списка.",
    "NO_INN_LINK": "Нет подтверждённой связи с МНН. Проверить название или принадлежность к группе.",
    "UNVERIFIED_ROLE": "Цитата не подтверждает предложенную роль препарата.",
}


def e(value):
    return escape(str(value if value is not None else "—"), quote=True)


def amount(value, currency):
    return f"{e(value)} {e(currency)}" if value is not None else "—"


def excerpt(record):
    note = f'<p class="note">Контекст таблицы · {e(record["context"])}</p>' if record.get("context") else ""
    return f"<blockquote><small>{e(record['location'])}</small><p>{e(record['quote'])}</p>{note}</blockquote>"


def card(row):
    letter = row["category"]
    tag = {"А": "a", "Б": "b", "В": "v"}.get(letter, "review")
    label = "Категория " + letter if letter else "Сверить"
    subject = row["inn"] or "МНН не установлено"
    source = (
        f'<a href="{e(row["url"])}" rel="noreferrer">КР {e(row["edition"])} · {e(row["title"])} ↗</a>'
        if row.get("edition")
        else ""
    )
    links = ", ".join(dict.fromkeys(g["term"] for g in row["groups"]))
    groups = f'<p class="note">Группы для поиска · {e(links)}</p>' if links else ""
    reported = {(r["location"], r["quote"]) for r in row["evidence"]}
    grouped = set()
    chains = []
    for g in row.get("grounds") or ():
        if not g.get("proof"):
            continue
        addresses = {(p["location"], p["quote"]) for p in g["proof"]}
        if not addresses <= reported:
            continue
        label = _PROOF_LABELS[g["grounding_reason"]]
        grouped.update(addresses)
        parts = "".join(excerpt(p) for p in g["proof"])
        status = (_APPLICABILITY.get(g["applicability"], g["applicability"])
                  if g["conditions"] else "дополнительных условий не выявлено")
        chains.append(
            f'<section><b>{e(label)}</b> · {e(status)}{parts}</section>'
        )
    evidence = "".join(excerpt(r) for r in row["evidence"] if (r["location"], r["quote"]) not in grouped)
    if evidence or chains:
        evidence = "<h3>Цитаты из разбора</h3>" + "".join(dict.fromkeys(chains)) + evidence
    guide = ""
    if not letter and row.get("grounds"):
        issues = []
        for g in row["grounds"]:
            if g["action"] == "restrict":
                issues.append(
                    "Сверить, относится ли ограничение в цитате к цели и способу применения в заявке."
                )
            if not g["grounded"] and g["model_category"]:
                issues.append(_REVIEW.get(g.get("grounding_reason"), "Сверить роль препарата по цитате КР."))
            for c in g["conditions"]:
                if c["status"] in {"UNKNOWN", "CONFLICT", "NOT_MET"}:
                    issues.append("Проверить условие из КР — " + c["text"])
        if issues:
            guide = (
                "<h3>Что проверить</h3><ul>"
                + "".join(f"<li>{e(x)}</li>" for x in dict.fromkeys(issues))
                + "</ul>"
            )
    example = row["candidates"][:5]
    more = (
        (
            f"<details><summary>Посмотреть фрагменты поиска ({len(example)} из {len(row['candidates'])})</summary>"
            '<p class="note">Совпадение в поиске само по себе не подтверждает категорию.</p>'
            + "".join(excerpt(r) for r in example)
            + "</details>"
        )
        if example
        else ""
    )
    error = f" · {e(row['error_code'])}" if row.get("error_code") else ""
    return f"""<article>
    <div class="top"><div><small>{e(row["item"])} / {e(row["diagnosis_id"])} · {amount(row["amount"], row["currency"])}</small>
    <h2>{e(row["purchase"])}</h2></div><strong class="{tag}">{e(label)}</strong></div>
    <p>МНН · {e(subject)}<br>{e(row["icd"])} · {e(row["diagnosis"])}</p>
    <p class="why">{e(row["reason"])}</p>{source}{groups}{guide}{evidence}{more}
    <footer>{e(row["status"])}{error} · Упоминаний МНН — {row["mentions"]} · Пакетов — {row["packets"]}</footer>
    </article>"""


_STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f2f5f4;color:#163037;font:16px/1.5 'Segoe UI',sans-serif}
main{width:min(920px,94%);margin:38px auto}header,article{padding:26px 32px;border-radius:16px}
header{background:#123d42;color:#fff}h1,h2,h3,p{margin:0}h1{font-size:30px;font-weight:600;letter-spacing:-.6px}
h2{font-size:23px;margin-top:3px}h3{font-size:16px;margin-top:20px}p{margin:12px 0}
.grid,.top{display:flex;justify-content:space-between;align-items:flex-start;gap:14px;flex-wrap:wrap}
.grid{margin:22px 0 0;padding-top:16px;border-top:1px solid #477073}.grid b{display:block;font-size:23px;color:#b9efdc}
article{margin:18px 0;background:white;box-shadow:0 2px 6px #1630370c;border:1px solid #dfe7e5;overflow-wrap:anywhere}
small,footer,.note{font-size:14px;color:#516c72}header small{color:#b9efdc;letter-spacing:1px}
strong{border-radius:8px;padding:7px 14px;background:#fff0d7;color:#814711}
.a{color:#085742;background:#cdf2e2}.b{color:#184e87;background:#dfedff}.v{color:#753460;background:#f9e4f2}
.why,blockquote{background:#f3f7f7;padding:12px 16px;border-left:3px solid #6faeaa;margin:12px 0}
a,summary{color:#00696c;font-weight:600}summary{cursor:pointer}details,footer{margin-top:16px}
blockquote p{margin:6px 0;white-space:pre-line}.top>div{max-width:100%}footer{border-top:1px solid #dae7e8;padding-top:12px}
@media print{body{background:white}article{break-inside:avoid}header,header small,.grid b{color:#163037}details{display:none}}
"""


def render(data):
    rows = data["rows"]
    assigned = sum(bool(r["category"]) for r in rows)
    total = " · ".join(amount(v, c) for c, v in data["totals"].items()) or "—"
    incomplete = (
        " (не все суммы указаны)" if any(not r["currency"] or r["amount"] is None for r in rows) else ""
    )
    return f"""<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Сверка · {e(data["request_id"])}</title><style>{_STYLE}</style><main>
    <header><small>MM6 &nbsp; / &nbsp; ВРАЧ-АССИСТЕНТ · ПРОТОТИП</small><h1>Заявка {e(data["request_id"])}</h1>
    <div class="grid"><div>Покупок<b>{data["purchases"]}</b></div><div>Пар с категорией<b>{assigned}</b></div>
    <div>Пар для сверки<b>{len(rows) - assigned}</b></div><div>По заявке{incomplete}<b>{total}</b></div></div></header>
    <p>Категории предложены для проверки комиссией. Каждая покупка учтена в сумме один раз.
    Дозировки и размер выплаты не оцениваются.</p>
    <p class="note">{e(data["engine"])} · {e(data["mode"])} · {e(data["registry"])}<br>
    Использованы локальные снимки. Актуальность КР на дату заявки требует проверки.</p>
    {"".join(card(r) for r in rows)}
    </main></html>"""


def save(data, output: Path):
    output.mkdir(parents=True, exist_ok=False)
    (output / "result.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    page = output / "report.html"
    page.write_text(render(data), encoding="utf-8")
    return page

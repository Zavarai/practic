import csv
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from math import log
from pathlib import Path
from statistics import median

FOLDER = Path(__file__).resolve().parent
CUTOFF = datetime.fromisoformat("2026-07-01T00:00:00+03:00")
CHECK = "Проверка заявки"
MANAGER = "Согласование руководителем"
BUDGET = "Согласование бюджета"
LEGAL = "Проверка договора"
EXECUTE = "Исполнение заявки"
AUDIT = "Внеплановая проверка"
REWORK = "Доработка заявки"
ROLES = {
    CHECK: "specialist", MANAGER: "manager", BUDGET: "finance",
    LEGAL: "legal", EXECUTE: "procurement", AUDIT: "auditor", REWORK: "requester",
}


def work_minutes(start, end):
    # Из каждого буднего дня берём только время с 9 до 18.
    day = start.replace(hour=0, minute=0, second=0, microsecond=0)
    seconds = 0
    while day <= end:
        if day.weekday() < 5:
            left = max(start, day + timedelta(hours=9))
            right = min(end, day + timedelta(hours=18))
            seconds += max(0, (right - left).total_seconds())
        day += timedelta(days=1)
    return seconds / 60


def load_cases():
    cases = defaultdict(list)
    ids = set()
    with (FOLDER / "students.csv").open(encoding="utf-8-sig", newline="") as source:
        for row in csv.DictReader(source):
            assert row["EventId"] and row["EventId"] not in ids
            ids.add(row["EventId"])
            row["EventIndex"] = int(row["EventIndex"])
            row["time"] = datetime.fromisoformat(row["Timestamp"]).astimezone(CUTOFF.tzinfo)
            cases[row["ProcessInstanceId"]].append(row)

    for events in cases.values():
        events.sort(key=lambda x: x["EventIndex"])
        assert [x["EventIndex"] for x in events] == list(range(1, len(events) + 1))
        assert all(a["time"] <= b["time"] for a, b in zip(events, events[1:]))
        assert events[0]["EventType"] == "process_started"
        assert events[1]["EventType"] == "automatic_completed"
        for field in ("RequestType", "Amount", "TemplateVersion"):
            assert len({x[field] for x in events}) == 1
    return cases


def pair_tasks(cases):
    opened = {}
    seen = set()
    groups = defaultdict(list)
    for events in cases.values():
        for row in events:
            key = row["TaskId"]
            if row["EventType"] == "task_created":
                assert key and key not in seen
                seen.add(key)
                opened[key] = row
            elif row["EventType"] == "task_completed":
                start = opened.pop(key)
                for field in ("ProcessInstanceId", "ActivityId", "ActivityName"):
                    assert start[field] == row[field]
                row["minutes"] = work_minutes(start["time"], row["time"])
                row["seconds"] = (row["time"] - start["time"]).total_seconds()
                groups[row["RequestType"], row["ActivityName"]].append(row)
    return groups, opened.values()


def outcome(events):
    if events[-1]["EventType"] == "process_completed":
        return events[-1]["Result"]
    return "open"


def required_steps(kind):
    steps = [CHECK, MANAGER, BUDGET]
    if kind == "contract":
        steps.append(LEGAL)
    return steps + [EXECUTE]


def check_case(events, typical, return_counts):
    kind = events[0]["RequestType"]
    tasks = [x for x in events if x["EventType"] == "task_completed"]
    route = [x["ActivityName"] for x in tasks]
    if outcome(events) == "fulfilled":
        required = required_steps(kind)
        for name in required:
            if name not in route:
                yield "Пропуск обязательного этапа", (
                    f"Заявка {kind} завершена с fulfilled без этапа «{name}». "
                    "Закрытые задания по порядку: " + " → ".join(route))

        # После доработки проверка и решение руководителя могут повторяться.
        present = [name for name in required if name in route]
        if sorted(present, key=route.index) != present:
            order = ", ".join(f"{x['EventIndex']} — {x['ActivityName']}" for x in tasks)
            yield "Нарушение порядка этапов", (
                f"Заявка {kind}. Фактический порядок закрытия: {order}. "
                "Обязательный порядок: " + " → ".join(required) + ".")

    for row in tasks:
        name = row["ActivityName"]
        if row["Role"] != ROLES[name]:
            same = " UserId совпадает с инициатором." if row["UserId"] == events[0]["UserId"] else ""
            yield "Неверная роль", (
                f"Событие {row['EventIndex']}, «{name}». Решение {row['Result']} принял "
                f"{row['Role']}, по условию нужен {ROLES[name]}.{same}")

    for left, right in zip(tasks, tasks[1:]):
        if left["ActivityName"] == right["ActivityName"] == CHECK:
            yield "Повторная проверка без возврата", (
                f"Проверки закрыты подряд в событиях {left['EventIndex']} и {right['EventIndex']}. "
                f"TaskId начинаются с {left['TaskId'][:8]} и {right['TaskId'][:8]}. "
                "Между проверками нет возврата. Уточнить основание второй проверки.")

    returns = sum(x["Result"] == "return" for x in tasks)
    if returns >= 3:
        yield "Многократные возвраты", (
            f"Возвратов руководителем — {returns}, доработок — {route.count(REWORK)}. "
            f"В {return_counts[1]} из {sum(return_counts.values()) - return_counts[0]} заявок "
            "с возвратами был один цикл. Проверить причины исправлений.")
    if AUDIT in route:
        indices = [str(x["EventIndex"]) for x in tasks if x["ActivityName"] == AUDIT]
        yield "Внеплановые проверки", (
            f"Дополнительный контроль auditor, события {', '.join(indices)}. "
            "Уточнить основание. Порядок: " + " → ".join(route))

    if len(tasks) >= 2 and max(x["seconds"] for x in tasks) < 60:
        times = ", ".join(f"{x['ActivityName']} — {x['seconds']:.0f} с" for x in tasks)
        yield "Слишком быстрое выполнение", (
            f"Каждое задание закрыто быстрее минуты. {times}. "
            f"Медиана этапа «Проверка заявки» для {kind} — {typical[kind, CHECK]:.1f} "
            "рабочих мин. Проверить автоматизацию.")

    for row in tasks:
        name = row["ActivityName"]
        base = typical[kind, name]
        if row["minutes"] > 10 * base:
            category = "Длительная проверка заявки" if name == CHECK else "Длительное задание"
            yield category, (
                f"«{name}», событие {row['EventIndex']}. Длительность {row['minutes']:.0f} рабочих мин "
                f"({row['seconds'] / 3600:.1f} календарных ч). Медиана для {kind} "
                f"{base:.1f} мин, превышение в {row['minutes'] / base:.1f} раза.")


def analyze(cases, cutoff):
    groups, opened = pair_tasks(cases)
    typical = {key: median(x["minutes"] for x in rows) for key, rows in groups.items()}
    returns = Counter(sum(x["Result"] == "return" for x in e) for e in cases.values())
    findings = []
    for pid, events in cases.items():
        for category, explanation in check_case(events, typical, returns):
            findings.append((pid, category, explanation))

    for row in opened:
        kind, name = row["RequestType"], row["ActivityName"]
        elapsed = work_minutes(row["time"], cutoff)
        base = typical[kind, name]
        if elapsed > 10 * base:
            findings.append((row["ProcessInstanceId"], "Зависшее задание",
                f"«{name}» открыто с {row['Timestamp']}. К {cutoff:%d.%m.%Y} прошло не менее "
                f"{int(elapsed)} полных рабочих мин. Медиана закрытых заданий этого этапа "
                f"для {kind} — {base:.1f} мин. Проверить статус и наличие записи о закрытии."))
    return findings, groups, opened, returns


def check_times(groups):
    # Второй способ проверки времени. Сравниваем логарифмы рабочих минут.
    unusual = set()
    by_limits = set()
    ratios = []
    seconds = []
    for rows in groups.values():
        base = median(x["minutes"] for x in rows)
        ratios.extend(x["minutes"] / base for x in rows)
        seconds.extend(x["seconds"] for x in rows)
        if len(rows) < 20:
            continue
        values = [log(x["minutes"]) for x in rows]
        center = median(values)
        mad = median(abs(v - center) for v in values)
        if not mad:
            continue
        for row, value in zip(rows, values):
            if 0.67449 * abs(value - center) / mad > 4:
                unusual.add(row["TaskId"])
            if row["seconds"] < 60 or row["minutes"] > 10 * base:
                by_limits.add(row["TaskId"])
    print("Быстрее минуты:", sum(t < 60 for t in seconds))
    print("Границы разрыва в секундах:", max((t for t in seconds if t < 60), default=None),
          min((t for t in seconds if t >= 60), default=None))
    print("Порог в медианах и число долгих заданий:",
          {limit: sum(r > limit for r in ratios) for limit in (5, 10, 15)})
    print("Задания по второму методу и число расхождений:", len(unusual), len(unusual ^ by_limits))


def main():
    all_cases = load_cases()
    cases = {pid: [x for x in e if x["time"] <= CUTOFF]
             for pid, e in all_cases.items() if e[0]["time"] <= CUTOFF}
    findings, groups, opened, returns = analyze(cases, CUTOFF)
    print("События в файле и на срезе:", sum(map(len, all_cases.values())), sum(map(len, cases.values())))
    print("Заявки с поздними событиями:", sum(e[-1]["time"] > CUTOFF for e in all_cases.values()))
    print("Задания, закрытые и открытые:", sum(map(len, groups.values())), len(opened))
    print("Возвраты на заявку:", returns)
    marked = {r[0] for r in findings}
    print("Строки и заявки с отклонениями:", len(findings), len(marked))
    print("Исходы отмеченных заявок:", Counter(outcome(cases[pid]) for pid in marked))
    for category, count in Counter(r[1] for r in findings).most_common():
        print(category, count)
    for kind in ("standard", "urgent", "contract"):
        subset = [e for e in cases.values() if e[0]["RequestType"] == kind]
        direct = sum(outcome(e) == "fulfilled" and
                     [x["ActivityName"] for x in e if x["EventType"] == "task_completed"] == required_steps(kind)
                     for e in subset)
        print(kind, len(subset), Counter(map(outcome, subset)), "прямой маршрут", direct)
        for (request, name), rows in groups.items():
            if request == kind:
                work = median(x["minutes"] for x in rows)
                calendar = median(x["seconds"] for x in rows) / 60
                print(f"{name}: {len(rows)}, рабочие мин {work:.1f}, календарные мин {calendar:.1f}")
    check_times(groups)

    # Сравниваем основной срез с полной выгрузкой, в CSV идёт только основной.
    end = max(CUTOFF, max(e[-1]["time"] for e in all_cases.values()))
    full = analyze(all_cases, end)[0]
    same = Counter(x[:2] for x in findings) == Counter(x[:2] for x in full)
    print("Заявки и типы отклонений совпали на двух срезах:", same)
    assert len(set(findings)) == len(findings)
    with (FOLDER / "anomalies.csv").open("w", encoding="utf-8-sig", newline="") as target:
        writer = csv.writer(target)
        writer.writerow(("ProcessInstanceId", "AnomalyType", "Explanation"))
        writer.writerows(findings)


if __name__ == "__main__":
    main()

import csv
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

FOLDER = Path(__file__).resolve().parent
CUTOFF = datetime.fromisoformat("2026-07-01T00:00:00+03:00")
ROLES = {
    "Проверка заявки": "specialist",
    "Согласование руководителем": "manager",
    "Проверка бюджета": "finance",
    "Юридическая проверка": "legal",
    "Исполнение заявки": "procurement",
    "Доработка заявки": "requester",
}
HOURS = {
    "Проверка заявки": (0.5, 48),
    "Согласование руководителем": (0.5, 72),
    "Проверка бюджета": (0.5, 48),
    "Юридическая проверка": (1, 72),
    "Исполнение заявки": (1, 168),
    "Доработка заявки": (0.5, 120),
}


def find_anomalies(events):
    activities = [event["ActivityName"] for event in events]
    event_types = [event["EventType"] for event in events]
    tasks = [event for event in events if event["EventType"] == "task_completed"]
    first = events[0]
    final = next((event for event in events if event["EventType"] == "process_completed"), None)

    # Проверяем начало, роли и обязательные этапы.
    if event_types[0] != "process_started":
        yield "Неверное начало", "Процесс не начинается с process_started"
    if len(events) > 1 and "automatic_completed" not in event_types:
        yield "Отсутствует регистрация", "Нет automatic_completed после старта"

    for task in tasks:
        activity, role = task["ActivityName"], task["Role"]
        if activity in ROLES and role != ROLES[activity]:
            yield "Неверная роль", f'Этап "{activity}" выполнен ролью {role}, ожидалась {ROLES[activity]}'
    auditor = next((task for task in tasks if task["Role"] == "auditor"), None)
    if auditor:
        yield "Внеплановая проверка", f'Участие auditor на этапе "{auditor["ActivityName"]}"'

    if final and final["Result"] == "fulfilled":
        required = ["Проверка заявки", "Согласование руководителем", "Проверка бюджета"]
        if first["RequestType"] == "contract":
            required.append("Юридическая проверка")
        required.append("Исполнение заявки")
        for activity in required:
            if activity not in activities:
                yield "Пропущен обязательный этап", f'Успешная заявка без этапа "{activity}"'

    # Измеряем время между созданием и завершением одной задачи.
    task_events = defaultdict(dict)
    for event in events:
        if event["TaskId"]:
            task_events[event["TaskId"]].setdefault(event["EventType"], event)
    for pair in task_events.values():
        if "task_created" not in pair or "task_completed" not in pair:
            continue
        created, completed = pair["task_created"], pair["task_completed"]
        start = datetime.fromisoformat(created["Timestamp"])
        end = datetime.fromisoformat(completed["Timestamp"])
        hours = (end - start).total_seconds() / 3600
        activity = created["ActivityName"]
        if hours < 0.0167:
            yield "Слишком быстро", f'Задача "{activity}" выполнена за {hours * 60:.1f} минут (< 1 мин)'
        if hours > 720:
            yield "Чрезмерная длительность", f'Задача "{activity}" выполнялась {hours / 24:.1f} дней (> 30 дней)'
        if activity in HOURS:
            minimum, maximum = HOURS[activity]
            if hours < minimum:
                yield "Подозрительно быстро", f'Задача "{activity}" за {hours:.1f}ч (обычно > {minimum}ч)'
            elif hours > maximum:
                yield "Подозрительно долго", f'Задача "{activity}" за {hours / 24:.1f} дней (обычно < {maximum / 24:g} дней)'

    for i, event in enumerate(events[:-1]):
        if event["Result"] == "return" and "Доработка заявки" not in activities[i + 1:]:
            yield "Возврат без доработки", f'После возврата на "{event["ActivityName"]}" нет доработки'

    for current, following in zip(activities, activities[1:]):
        if current == following and current not in ("Проверка заявки", ""):
            yield "Дубликат этапа", f'Этап "{current}" повторяется дважды подряд'
            break

    amount = float(first["Amount"]) if first["Amount"] else float("nan")
    if amount > 1_000_000:
        yield "Аномально большая сумма", f"Сумма {amount:.2f} руб превышает 1 млн"
    if amount <= 0:
        yield "Некорректная сумма", f"Сумма {amount:g} <= 0"

    if not final:
        start = datetime.fromisoformat(first["Timestamp"])
        days = (CUTOFF - start).total_seconds() / 86400
        if days > 150:
            yield "Зависший процесс", f"Процесс открыт {days:.0f} дней без завершения (> 150 дней)"

    approvals = [
        i for i, event in enumerate(events)
        if event["ActivityName"] == "Согласование руководителем"
        and event["EventType"] == "task_completed"
    ]
    for left, right in zip(approvals, approvals[1:]):
        if not any(event["Result"] == "return" for event in events[left + 1:right]):
            yield "Повторное согласование", "Несколько согласований без промежуточного возврата"
            break


def main():
    processes = defaultdict(list)
    with (FOLDER / "students.csv").open(encoding="utf-8-sig", newline="") as source:
        for event in csv.DictReader(source):
            event["EventIndex"] = int(event["EventIndex"])
            processes[event["ProcessInstanceId"]].append(event)

    anomalies = []
    for process_id, events in processes.items():
        events.sort(key=lambda event: event["EventIndex"])
        for category, explanation in find_anomalies(events):
            anomalies.append((process_id, category, explanation))

    with (FOLDER / "anomalies.csv").open("w", encoding="utf-8-sig", newline="") as target:
        writer = csv.writer(target)
        writer.writerow(("ProcessInstanceId", "AnomalyType", "Explanation"))
        writer.writerows(anomalies)

    print(f"Заявок: {len(processes)}. Найдено аномалий: {len(anomalies)}.")
    for category, count in Counter(row[1] for row in anomalies).most_common():
        print(f"{category}: {count}")


if __name__ == "__main__":
    main()

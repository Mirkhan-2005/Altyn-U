import re

from bs4 import BeautifulSoup


class JournalError(Exception):
    pass

def extra_exam_columns(columns):
    """Дополнительные результаты экзамена перед итоговой оценкой."""
    try:
        start = columns.index("Итоговый контроль") + 1
        end = columns.index("Итоговая оценка / %")
    except ValueError:
        return ()

    extra = columns[start:end]

    # Старый формат: дополнительных колонок нет.
    # Новый формат: одна или две колонки для результатов экзамена.
    if not 1 <= len(extra) <= 2:
        return ()

    if any(not name.strip() or len(name) > 255 for name in extra):
        return ()

    return tuple(extra)

def expand_rows(rows):
    """Разворачивает rowspan/colspan без сдвига колонок."""
    if not rows or len(rows) > 2000:
        raise JournalError("Неожиданное количество строк таблицы.")

    grid = [{} for _ in rows]

    for r, row in enumerate(rows):
        c = 0

        for cell in row.find_all(["td", "th"], recursive=False):
            while c in grid[r]:
                c += 1

            try:
                height = int(cell.get("rowspan", 1))
                width = int(cell.get("colspan", 1))
            except (TypeError, ValueError):
                raise JournalError(
                    "Некорректные размеры объединённой ячейки."
                )

            if not (
                1 <= height <= len(rows) - r
                and 1 <= width <= 80 - c
            ):
                raise JournalError(
                    "Размеры таблицы не поддерживаются."
                )

            value = " ".join(
                cell.get_text(" ", strip=True).split()
            )

            for rr in range(r, r + height):
                for cc in range(c, c + width):
                    if cc in grid[rr]:
                        raise JournalError(
                            "Объединённые ячейки пересекаются."
                        )

                    grid[rr][cc] = value

            c += width

    width = max(len(row) for row in grid)

    if not width or any(
        set(row) != set(range(width))
        for row in grid
    ):
        raise JournalError(
            "В таблице пропущены ячейки. Разбор остановлен."
        )

    return [
        [row[c] for c in range(width)]
        for row in grid
    ]


def parse_journal(
    html,
    year,
    term,
    expected_student_id=None,
):
    soup = BeautifulSoup(html, "html.parser")

    form = soup.find(
        "form",
        action="current_progress_gradebook_student",
    )

    if form is None:
        raise JournalError(
            "Форма журнала не найдена. "
            "Возможно, получена страница входа."
        )

    owner = form.find(
        "input",
        attrs={"name": "studentID"},
    )
    owner_id = owner.get("value", "") if owner else ""

    if not re.fullmatch(r"[0-9]+", owner_id):
        raise JournalError("В журнале не указан ID студента.")

    if (
        expected_student_id is not None
        and int(owner_id) != expected_student_id
    ):
        raise JournalError(
            "Журнал не соответствует владельцу сессии."
        )

    def options(name, expected):
        select = form.find(
            "select",
            attrs={"name": name},
        )

        if select is None:
            raise JournalError(f"Не найден список {name}.")

        selected = select.select("option[selected]")

        if (
            len(selected) != 1
            or selected[0].get("value") != str(expected)
        ):
            raise JournalError(
                f"Получен другой учебный год или период: {name}."
            )

        return [
            {
                "value": option.get("value"),
                "label": option.get_text(" ", strip=True),
            }
            for option in select.find_all("option")
        ]

    years = options("year", year)
    terms = options("term", term)


        # Таблица журнала существует даже без строк дисциплин.
    tables = [
        table
        for table in soup.find_all("table")
        if table.select_one("thead")
        and "bordered" in table.get("class", [])
    ]

    if len(tables) != 1:
        raise JournalError(
            "Таблица с дисциплинами не найдена или неоднозначна."
        )

    table = tables[0]

    head = expand_rows(
        table.find("thead").find_all(
            "tr",
            recursive=False,
        )
    )

    # Объединяем двухуровневые заголовки.
    # Например: "Итоговая оценка / %".
    columns = [
        " / ".join(
            dict.fromkeys(
                row[c]
                for row in head
                if row[c]
            )
        )
        for c in range(len(head[0]))
    ]

    if columns[:3] != [
        "Дисциплина",
        "Учебный поток",
        "Преподаватель",
    ]:
        raise JournalError("Заголовки журнала изменились.")

    if len(set(columns)) != len(columns):
        raise JournalError(
            "Найдены повторяющиеся заголовки колонок."
        )

    
    common_columns = {
        "Дисциплина",
        "Учебный поток",
        "Преподаватель",
        "РК1",
        "Р1",
        "РК2",
        "Р2",
        "Оценка за курсовую работу",
        "Практика",
        "Исследоват. работа",
        "Рейтинг допуска",
        "Итоговый контроль",
        "Итоговая оценка / %",
        "Итоговая оценка / Буквенная",
    }

    weekly_columns = {
        str(week) for week in range(1, 16)
    } | {"ТК1", "ТК1 ОБЩ.", "ТК2", "ТК2 ОБЩ."}

    full_columns = common_columns | weekly_columns

    # Обычный период содержит недельные колонки.
    # Дополнительный может иметь сокращённую таблицу.

    # Убираем дополнительные заголовки только для проверки схемы.
    # В самом списке columns они остаются вместе со своими значениями.
    extras = set(extra_exam_columns(columns)) - full_columns
    base_columns = set(columns) - extras

    valid_columns = base_columns == full_columns

    if term < 0 and base_columns == common_columns:
        valid_columns = True

    if not valid_columns:
        raise JournalError(
            "Неизвестный набор колонок журнала. "
            "Разбор остановлен."
        )

    body = table.find("tbody")

    if body is None:
        raise JournalError("Строки журнала не найдены.")


    
    rows = body.find_all("tr", recursive=False)

    # Сообщение об ошибке или неизвестная разметка
    # не должны считаться пустым журналом.
    if not rows and (
        body.get_text(strip=True) or body.find(True) is not None
    ):
        raise JournalError(
            "Вместо строк журнала получено неизвестное содержимое."
        )

    grid = expand_rows(rows) if rows else []

    if grid and len(grid[0]) != len(columns):
        raise JournalError(
            "Число колонок не совпадает с заголовками."
        )

    subjects = []

    for tag, values in zip(rows, grid):
        classes = tag.get("class", [])

        if "subject" in classes:
            subjects.append({
                "name": values[0],
                "rows": [],
            })
        elif "subject_study_groups" not in classes:
            raise JournalError(
                "Неизвестный тип строки журнала."
            )

        if (
            not subjects
            or values[0] != subjects[-1]["name"]
        ):
            raise JournalError(
                "Нарушена группировка дисциплин."
            )

        subjects[-1]["rows"].append({
            column: value if value != "" else None
            for column, value in zip(
                columns[1:],
                values[1:],
            )
        })



    return {
        "year": year,
        "academic_year": f"{year}–{year + 1}",
        "term": term,
        "available_years": years,
        "available_terms": terms,
        "columns": columns,
        "is_empty": not subjects,
        "subjects_count": len(subjects),
        "rows_count": len(grid),
        "subjects": subjects,
    }
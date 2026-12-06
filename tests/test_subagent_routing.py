"""Фаза 3: роутинг скиллов для субагентов + строгая валидация их результатов.

    venv\\Scripts\\python.exe -m unittest discover -s tests
"""
import gc
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

APP = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP))

import agent      # noqa: E402
import db         # noqa: E402
import skills     # noqa: E402
import subagents  # noqa: E402
import tools      # noqa: E402

_TMP = None
_OLD = None
PROJECT = {"id": "p_test", "name": "Тест", "folder": "", "full_access": 0}

SKILLS = [
    ("s_git", "git-flow", "git ветки, коммиты, merge и rebase",
     "---\nname: git-flow\n---\nТЕЛО-GIT: git checkout -b, merge, rebase\n", "git deploy"),
    ("s_pdf", "pdf-tools", "извлечение текста из pdf документов",
     "---\nname: pdf-tools\n---\nТЕЛО-PDF: текстовый слой, ocr\n", "pdf документы"),
    ("s_cook", "cooking", "рецепты ужина на кухне",
     "---\nname: cooking\n---\nТЕЛО-COOK: рецепт ужина\n", "кухня"),
]


def _seed():
    root = db.DATA / "test-skills"
    for sid, name, desc, text, tags in SKILLS:
        folder = root / sid
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "SKILL.md"
        path.write_text(text, "utf-8")
        db.run("INSERT INTO skills(id,name,description,tags,path,uses,created_at,updated_at)"
               " VALUES(?,?,?,?,?,?,?,?)",
               (sid, name, desc, tags, str(path), 0, db.now(), db.now()))
        db.run("INSERT INTO fts_skill(name,description,body,tags,id) VALUES(?,?,?,?,?)",
               (name, desc, skills.split_body(text), tags, sid))


def setUpModule():
    """Свой временный brain.db: тесты не трогают рабочую базу и скиллы."""
    global _TMP, _OLD
    _TMP = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    _OLD = (db.DATA, db.DB_PATH)
    db.DATA = Path(_TMP.name)
    db.DB_PATH = db.DATA / "brain.db"
    db.init()
    _seed()


def tearDownModule():
    global _TMP, _OLD
    db.DATA, db.DB_PATH = _OLD
    # sqlite-коннекты из db.q закрываются сборщиком мусора: на Windows файл
    # иначе остаётся занятым и временная папка не удаляется
    gc.collect()
    _TMP.cleanup()
    _TMP = _OLD = None


class TestRouteSkills(unittest.TestCase):
    def test_relevant_query_finds_skill(self):
        self.assertIn("git-flow", skills.route_skills("как сделать merge ветки git"))
        self.assertIn("pdf-tools", skills.route_skills("извлечь текст из pdf документа"))

    def test_returns_names_list(self):
        out = skills.route_skills("git merge")
        self.assertIsInstance(out, list)
        self.assertTrue(all(isinstance(x, str) for x in out))
        self.assertLessEqual(len(out), 3)

    def test_limit_is_respected(self):
        self.assertLessEqual(len(skills.route_skills("git pdf кухня ужин документ", limit=1)), 1)

    def test_empty_query_does_not_crash(self):
        out = skills.route_skills("")
        self.assertIsInstance(out, list)
        self.assertLessEqual(len(out), 3)

    def test_stop_words_only_does_not_crash(self):
        # нет осмысленных терминов — роутер отдаёт топ по uses, но не падает
        out = skills.route_skills("и в на по для что как это")
        self.assertIsInstance(out, list)
        self.assertLessEqual(len(out), 3)

    def test_garbage_query_does_not_crash(self):
        out = skills.route_skills("?!@# $%^ 1234567890 ~~~ нейросети квантовая-хромодинамика")
        self.assertIsInstance(out, list)

    def test_fts_failure_falls_back_to_like(self):
        real_q = db.q

        def broken_fts(sql, args=()):
            if "MATCH" in sql:
                raise RuntimeError("fts5 недоступен")
            return real_q(sql, args)

        with mock.patch("db.q", side_effect=broken_fts):
            out = skills.route_skills("merge ветки git")
        self.assertIn("git-flow", out)


class TestBuildSystemAllowedSkills(unittest.TestCase):
    def test_only_routed_skills_in_prompt(self):
        text = agent.build_system(PROJECT, "m1", None, allowed_skills=["git-flow"])
        self.assertIn("git-flow", text)
        self.assertIn("ДОСТУПНЫЕ СКИЛЛЫ (только эти, полный текст через skill_read)", text)
        self.assertNotIn("pdf-tools", text)
        self.assertNotIn("cooking", text)

    def test_empty_route_says_none(self):
        text = agent.build_system(PROJECT, "m1", None, allowed_skills=[])
        self.assertIn("(нет)", text)
        for _, name, _, _, _ in SKILLS:
            self.assertNotIn(f"- {name}:", text)

    def test_none_keeps_full_index(self):
        text = agent.build_system(PROJECT, "m1", None)
        self.assertIn("git-flow", text)
        self.assertIn("pdf-tools", text)

    def test_subagent_gets_report_format(self):
        text = agent.build_system(PROJECT, "m1", {"name": "саб", "is_subagent": 1})
        self.assertIn("ФОРМАТ ОТЧЁТА", text)
        self.assertIn("ОШИБКА: <почему>", text)

    def test_main_agent_has_no_report_format(self):
        text = agent.build_system(PROJECT, "m1", {"id": "a_main", "name": "стик",
                                                  "is_subagent": 0, "can_delegate": 1})
        self.assertNotIn("ФОРМАТ ОТЧЁТА", text)


class TestSkillToolsRouting(unittest.TestCase):
    def test_skill_read_outside_route_blocked(self):
        out = tools.call("skill_read", {"name": "pdf-tools"}, PROJECT, "c1",
                         allowed_skills=["git-flow"])
        self.assertIn("недоступен: скилл вне маршрута субагента", out)
        self.assertNotIn("ТЕЛО-PDF", out)

    def test_skill_read_inside_route_allowed(self):
        out = tools.call("skill_read", {"name": "git-flow"}, PROJECT, "c1",
                         allowed_skills=["git-flow"])
        self.assertIn("ТЕЛО-GIT", out)

    def test_skill_read_unrestricted_by_default(self):
        out = tools.call("skill_read", {"name": "pdf-tools"}, PROJECT, "c1")
        self.assertIn("ТЕЛО-PDF", out)

    def test_skill_list_filtered(self):
        out = tools.call("skill_list", {}, PROJECT, "c1", allowed_skills=["git-flow"])
        self.assertIn("git-flow", out)
        self.assertNotIn("pdf-tools", out)
        self.assertNotIn("cooking", out)


TARGET = {"id": "a_test", "name": "тестовый", "model": "m-sub", "provider": "test",
          "can_delegate": 0, "can_be_delegated": 1, "full_access": 0, "tools": ["*"]}


def fake_stream(text, calls=None):
    def _stream(*args, **kwargs):
        return {"text": text, "tool_calls": calls or [], "usage": {}, "reasoning": ""}
    return _stream


class TestSubagentWrapper(unittest.TestCase):
    def _run(self, text, allowed_skills=None, calls=None):
        with mock.patch("llm.get_provider", return_value={"name": "test", "model_default": "m-sub"}):
            with mock.patch("llm.stream", side_effect=fake_stream(text, calls)) as stream:
                out = subagents.run(TARGET, "задача", "", PROJECT, "c_test", "система",
                                    lambda kind, payload: None, lambda: False,
                                    timeout=20, allowed_skills=allowed_skills)
        return out, stream

    def test_header_format(self):
        out, _ = self._run("готово: 3 файла")
        self.assertTrue(out.startswith("[субагент «тестовый» · модель m-sub · "))
        self.assertRegex(out, r"· \d+\.\ds · статус done\]")
        self.assertIn("готово: 3 файла", out)

    def test_subagent_model_is_passed_to_llm(self):
        _, stream = self._run("ок")
        self.assertEqual(stream.call_args.args[0].get("name"), "test")
        self.assertEqual(stream.call_args.args[1], "m-sub")

    def test_error_text_gets_warning(self):
        out, _ = self._run("ОШИБКА: нет доступа к папке")
        self.assertIn("⚠ субагент сам сообщил о проблеме — проверь перед приёмкой", out)
        self.assertIn("ОШИБКА: нет доступа к папке", out)

    def test_unsure_text_gets_warning(self):
        out, _ = self._run("НЕУВЕРЕН: проверил только половину файлов")
        self.assertIn("⚠ субагент сам сообщил о проблеме", out)

    def test_normal_text_has_no_warning(self):
        out, _ = self._run("нашёл 5 совпадений, всё проверено")
        self.assertNotIn("⚠", out)
        self.assertNotIn("ПУСТОЙ ОТВЕТ", out)

    def test_empty_text_marked(self):
        out, _ = self._run("")
        self.assertIn("ПУСТОЙ ОТВЕТ", out)
        self.assertIn("(субагент не дал текстового ответа)", out)

    def test_allowed_skills_passed_to_tools(self):
        calls = [{"id": "c1", "type": "function",
                  "function": {"name": "skill_list", "arguments": "{}"}}]
        script = [{"text": "", "tool_calls": calls, "usage": {}, "reasoning": ""},
                  {"text": "итог", "tool_calls": [], "usage": {}, "reasoning": ""}]
        with mock.patch("tools.call", return_value="ok") as call:
            with mock.patch("llm.get_provider",
                            return_value={"name": "test", "model_default": "m-sub"}):
                with mock.patch("llm.stream", side_effect=lambda *a, **k: script.pop(0)):
                    out = subagents.run(TARGET, "задача", "", PROJECT, "c_test", "система",
                                        lambda kind, payload: None, lambda: False,
                                        timeout=20, allowed_skills=["git-flow"])
        self.assertEqual(call.call_args.kwargs.get("allowed_skills"), ["git-flow"])
        self.assertIn("итог", out)


if __name__ == "__main__":
    unittest.main()

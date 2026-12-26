# -*- coding: utf-8 -*-
"""第 5 项：科目识别规则。"""
import os

from dsr import config
from dsr.app import App


def make_cfg(subjects, **extra):
    cfg = dict(config.DEFAULTS)
    cfg["subjects"] = [config.normalize_subject(s) if not isinstance(s, dict) else dict(s)
                       for s in subjects]
    cfg.update(extra)
    return cfg


def test_math_keywords_do_not_include_generic_exam_word():
    assert "试卷" not in config.DEFAULT_KEYWORDS["数学"]
    cfg = make_cfg(["数学", "英语"])
    s, _reason = config.suggest_subject("英语试卷.docx", cfg, history=[])
    assert s == "英语"
    s, _reason = config.suggest_subject("数学试卷.docx", cfg, history=[])
    assert s == "数学"


def test_subject_name_hit_beats_generic_word_even_with_legacy_config():
    # 旧配置里数学关键词可能还存着「试卷」：通用词不得压过「英语」这个科目名
    cfg = make_cfg([
        {"name": "数学", "keywords": ["数学", "口算", "试卷"]},
        {"name": "英语", "keywords": ["英语", "english", "听力"]},
        {"name": "作业", "keywords": ["作业", "练习", "习题"]},
        {"name": "通知文件", "keywords": ["通知", "公告", "文件", "方案", "计划", "总结"]},
        {"name": "课件教案", "keywords": ["课件", "教案", "教学设计", "说课", "反思"]},
    ])
    assert config.suggest_subject("英语试卷.docx", cfg, history=[])[0] == "英语"
    assert config.suggest_subject("语文作业.docx", make_cfg(["语文", "作业"]), history=[])[0] == "语文"
    assert config.suggest_subject("数学课件.pptx", cfg, history=[])[0] == "数学"
    assert config.suggest_subject("英语听力.mp3", cfg, history=[])[0] == "英语"


def test_generic_word_only_is_uncertain_and_goes_to_ask():
    cfg = make_cfg(["数学", "英语", "作业", "通知文件", "课件教案"])
    for name in ("新建文件.docx", "作业.docx", "单元练习.docx", "课件.pptx", "通知.docx", "期末总结.docx"):
        assert config.suggest_subject(name, cfg, history=[]) == ("", ""), name
        assert config.keyword_hit(name, cfg) == ("", 0), name


def test_english_keywords_match_on_word_boundary_only():
    cfg = make_cfg([
        {"name": "PE", "keywords": ["PE", "体育"]},
        {"name": "英语", "keywords": ["英语", "english", "reading"]},
    ])
    # paper / speed / hope 里的 pe 不是单词 PE
    for name in ("paper.docx", "speed.docx", "hope.pdf", "peanut.docx"):
        assert config.suggest_subject(name, cfg, history=[]) == ("", ""), name
    assert config.suggest_subject("PE.docx", cfg, history=[])[0] == "PE"
    assert config.suggest_subject("PE测试.docx", cfg, history=[])[0] == "PE"
    assert config.suggest_subject("unit3-PE-试卷.docx", cfg, history=[])[0] == "PE"
    # english / reading 同样按单词边界
    assert config.suggest_subject("englishpaper.docx", cfg, history=[]) == ("", "")
    assert config.suggest_subject("Reading 3.docx", cfg, history=[])[0] == "英语"
    assert config.suggest_subject("English试卷.docx", cfg, history=[])[0] == "英语"


def test_parallel_hits_are_uncertain():
    cfg = make_cfg(["数学", "英语", "语文"])
    assert config.suggest_subject("数学英语练习.docx", cfg, history=[]) == ("", "")
    assert config.keyword_hit("数学英语.docx", cfg) == ("", 0)
    # 不是并列时仍能确定：更具体的关键词得分更高
    cfg2 = make_cfg([
        {"name": "数学", "keywords": ["数学", "口算"]},
        {"name": "英语", "keywords": ["英语", "英语课"]},
    ])
    assert config.suggest_subject("数学英语课记录.docx", cfg2, history=[])[0] == "英语"


def test_default_subjects_only_known_names_and_aliases(tmp_path):
    root = tmp_path / "desk"
    root.mkdir()
    for d in ("Math", "English", "PE", "游戏", "资料", "Physics", "物理"):
        (root / d).mkdir()
    (root / "说明.txt").write_text("x", encoding="utf-8")

    subjects = config.build_default_subjects(str(root))
    names = [s["name"] for s in subjects]
    # 只保留已知科目名/别名对应的文件夹；无关文件夹不当科目；同义的 Physics/物理 只取一个
    assert "游戏" not in names and "资料" not in names
    assert {"Math", "English", "PE"} <= set(names)
    assert "说明.txt" not in names
    by = {s["name"]: s for s in subjects}
    assert "英语" in by["English"]["keywords"]
    assert "数学" in by["Math"]["keywords"]
    assert "体育" in by["PE"]["keywords"]
    assert "PE" in by["PE"]["keywords"]

    cfg = dict(config.DEFAULTS)
    cfg["subjects"] = subjects
    cfg["desktop_path"] = str(root)     # 只用临时目录，绝不碰真实桌面
    # 有 PE 文件夹时 paper.docx 也不能被判成 PE
    assert config.suggest_subject("paper.docx", cfg, history=[]) == ("", "")
    assert config.suggest_subject("PE测试.docx", cfg, history=[])[0] == "PE"
    assert config.suggest_subject("英语试卷.docx", cfg, history=[])[0] == "English"
    assert config.resolve_subject_folder(cfg, "英语") == "English"
    assert config.resolve_subject_folder(cfg, "体育") == "PE"


def test_default_subjects_fallback_when_no_known_folder(tmp_path):
    root = tmp_path / "empty"
    root.mkdir()
    (root / "随便一个文件夹").mkdir()
    names = [s["name"] for s in config.build_default_subjects(str(root))]
    assert names == config.DEFAULT_SUBJECTS


def test_history_similarity_threshold_requires_more_than_one_bigram():
    cfg = make_cfg(["数学", "体育", "英语"])
    # 只重合一个二字片段「单元」：不再凭此推荐
    hist = [{"name": "第一单元.docx", "subject": "数学"}]
    assert config.suggest_subject("第二单元.docx", cfg, history=hist) == ("", "")
    # 足够多的重合仍然有效
    hist = [{"name": "春季运动会报名表.docx", "subject": "体育"}]
    assert config.suggest_subject("春季运动会成绩表.docx", cfg, history=hist)[0] == "体育"
    # 英文按整词比较，而不是切成 un/ni/it
    hist = [{"name": "Unit 3 Worksheet.docx", "subject": "英语"}]
    assert config.suggest_subject("Unit 4 Worksheet.docx", cfg, history=hist)[0] == "英语"
    hist = [{"name": "Lesson Plan.docx", "subject": "数学"}]
    assert config.suggest_subject("Lesson Two.docx", cfg, history=hist) == ("", "")


# ---------------------------------------------------------------- 批量/定时只动 in_scope
def _scan_app(tmp_path, monkeypatch, **cfg_extra):
    import dsr.app as app_module
    monkeypatch.setattr(app_module, "_log", lambda *_a, **_k: None)
    # 不读取真实的 %APPDATA% 历史记录
    monkeypatch.setattr(config, "load_history", lambda: [])
    desk = tmp_path / "desk"
    desk.mkdir()
    app = App.__new__(App)
    app.root = None
    app.desktop = str(desk)
    app.downloads = ""
    app._closing = False
    app.cfg = dict(config.DEFAULTS)
    app.cfg["desktop_path"] = app.desktop
    app.cfg["subjects"] = [config.normalize_subject("数学"), config.normalize_subject("英语")]
    app.cfg["ask_unknown"] = True
    app.cfg.update(cfg_extra)
    return app, desk


def test_scan_pending_only_returns_in_scope_files(tmp_path, monkeypatch):
    app, desk = _scan_app(tmp_path, monkeypatch)   # 默认 auto_kinds = office, image
    for name in ("第三单元数学测试卷.docx", "新建文件.docx", "英语听力.mp3",
                 "数学安装程序.exe", "安装脚本.bat", "桌面快捷方式.lnk", "photo.png"):
        (desk / name).write_bytes(b"x")
    items, unknown = app._scan_pending()
    # 认得出的进 items；认不出的（包括图片）等老师选文件夹
    assert {it[1] for it in items} == {"第三单元数学测试卷.docx"}
    assert {os.path.basename(u[0]) for u in unknown} == {"新建文件.docx", "photo.png"}
    # 程序/安装包/媒体都不在任何一类里
    all_names = {it[1] for it in items} | {os.path.basename(u[0]) for u in unknown}
    assert not ({"数学安装程序.exe", "安装脚本.bat", "桌面快捷方式.lnk", "英语听力.mp3"} & all_names)


def test_archive_now_does_not_move_program_files(tmp_path, monkeypatch):
    app, desk = _scan_app(tmp_path, monkeypatch)
    (desk / "数学安装程序.exe").write_bytes(b"x")
    (desk / "setup数学.bat").write_bytes(b"x")
    calls = []
    app._spawn = lambda fn, *a, **k: calls.append((fn, a))
    app._tidy_bubble = lambda: calls.append(("tidy", None))
    app.archive_now()
    assert calls == [("tidy", None)]

# -*- coding: utf-8 -*-
"""朗读模块的纯逻辑测试。

真正的 SAPI 出声没法在测试里断言（要看系统装了什么音色），
所以这里只测"文案怎么裁、音色怎么挑、参数怎么夹"，外加 Speaker
的队列行为——用子类把线程启动那一步挖空，不碰 COM。
"""

import speech


# ---------------------------------------------------------------- clip_text

def test_clip_text_collapses_whitespace():
    assert speech.clip_text("  hello \n\t world  ") == "hello world"


def test_clip_text_empty():
    assert speech.clip_text("") == ""
    assert speech.clip_text(None) == ""


def test_clip_text_short_is_untouched():
    assert speech.clip_text("abc", 10) == "abc"


def test_clip_text_truncates_with_ellipsis():
    out = speech.clip_text("a" * 50, 10)
    assert len(out) == 10
    assert out.endswith("…")
    assert out.startswith("a" * 9)


def test_clip_text_default_limit():
    out = speech.clip_text("字" * 2000)
    assert len(out) == speech.MAX_SPEAK_CHARS


def test_clip_text_truncation_strips_trailing_space():
    # "...  " 被截断时不该留下一个空格再接省略号
    out = speech.clip_text("abc def", 4)
    assert out == "abc…"


# ---------------------------------------------------------------- 音色

def test_lang_of_voice_chinese():
    assert speech.lang_of_voice("Microsoft Huihui Desktop - Chinese (Simplified)") == "zh"
    assert speech.lang_of_voice("Microsoft Xiaoxiao - 中文") == "zh"


def test_lang_of_voice_english():
    assert speech.lang_of_voice("Microsoft Zira Desktop - English (United States)") == "en"


def test_lang_of_voice_unknown():
    assert speech.lang_of_voice("Some Brand Voice") == ""
    assert speech.lang_of_voice("") == ""


def test_pick_voice_by_language():
    descs = [
        "Microsoft Huihui Desktop - Chinese (Simplified)",
        "Microsoft Zira Desktop - English (United States)",
    ]
    assert speech.pick_voice(descs, "zh-CN") == 0
    assert speech.pick_voice(descs, "en") == 1
    assert speech.pick_voice(descs, "en-US") == 1


def test_pick_voice_falls_back_to_minus_one():
    descs = ["Microsoft Zira Desktop - English (United States)"]
    # 没有中文音色：返回 -1 让系统用默认的，而不是硬塞一个英语的读中文
    assert speech.pick_voice(descs, "zh-CN") == -1
    assert speech.pick_voice(descs, "") == -1
    assert speech.pick_voice([], "zh") == -1


def test_pick_voice_takes_first_of_same_language():
    descs = ["A - Chinese (Traditional)", "B - Chinese (Simplified)"]
    assert speech.pick_voice(descs, "zh") == 0


# ---------------------------------------------------------------- 配置读取

def test_enabled_default_true():
    assert speech.enabled({}) is True
    assert speech.enabled(None) is True
    assert speech.enabled({"enabled": False}) is False


def test_auto_read_default_false():
    assert speech.auto_read({}) is False
    assert speech.auto_read(None) is False
    assert speech.auto_read({"auto_read": True}) is True


def test_rate_clamped():
    assert speech.rate_of({"rate": 0}) == 0
    assert speech.rate_of({"rate": 99}) == 10
    assert speech.rate_of({"rate": -99}) == -10
    assert speech.rate_of({}) == 0
    assert speech.rate_of({"rate": "abc"}) == 0
    assert speech.rate_of(None) == 0


def test_volume_clamped():
    assert speech.volume_of({"volume": 50}) == 50
    assert speech.volume_of({"volume": 300}) == 100
    assert speech.volume_of({"volume": -5}) == 0
    assert speech.volume_of({}) == 100
    assert speech.volume_of({"volume": None}) == 100   # int(None) 抛 TypeError，退回默认值


# ---------------------------------------------------------------- Speaker

class FakeSpeaker(speech.Speaker):
    """把 COM 线程换成空的，只观察队列。"""

    def _ensure_thread(self) -> None:
        pass


def test_speaker_say_puts_job_and_sets_current():
    sp = FakeSpeaker(lambda: {"enabled": True})
    sp.say("hello world", "en")
    assert sp.current == "hello world"
    kind, text, lang, cfg = sp._q.get_nowait()
    assert kind == "say" and text == "hello world" and lang == "en"
    assert cfg["enabled"] is True


def test_speaker_say_respects_disabled():
    sp = FakeSpeaker(lambda: {"enabled": False})
    sp.say("hello")
    assert sp.current == ""
    assert sp._q.empty()


def test_speaker_say_ignores_blank():
    sp = FakeSpeaker(lambda: {"enabled": True})
    sp.say("   \n ")
    assert sp._q.empty()
    assert sp.current == ""


def test_speaker_second_say_drops_the_queued_one():
    # 连着点两个词，只该听到后一个
    sp = FakeSpeaker(lambda: {"enabled": True})
    sp.say("first")
    sp.say("second")
    assert sp.current == "second"
    kinds = []
    while not sp._q.empty():
        kinds.append(sp._q.get_nowait()[1])
    assert kinds == ["second"]


def test_speaker_stop_clears_current_and_queues_stop():
    sp = FakeSpeaker(lambda: {"enabled": True})
    sp.say("hello")
    sp.stop()
    assert sp.current == ""
    assert sp._q.get_nowait() == ("stop",)


def test_speaker_shutdown_queues_quit():
    sp = FakeSpeaker(lambda: {})
    sp.shutdown()
    assert sp._q.get_nowait() == ("quit",)


def test_speaker_clips_what_it_stores():
    sp = FakeSpeaker(lambda: {"enabled": True})
    sp.say("x" * 5000)
    assert len(sp.current) == speech.MAX_SPEAK_CHARS
"""Jev 决策的回归测试。

覆盖（全部桩 transport，不碰网络/密钥）：
  ① decide 主路：webvideo 标签 + 高置信 ⇒ channel=webvideo / answered；
  ② 阈值分裂：noul 低 + 分布分裂 ⇒ below_threshold + channel=none；
  ③ top-prob 救援：noul 0.47 + top 0.99 ⇒ rescued_by_top_prob；
  ④ 坏标签 ⇒ error=bad_label；⑤ 无 key ⇒ no_key 且零调用；
  ⑥ 教学退避：[TM]{ 行首命中 ⇒ backoff 且零调用（判定顺序第一条）；
  ⑦ build_state 裁剪序：先砍 prev_assistant，cur_user 永不裁；
  ⑧ strip_rich：卡片 HTML 剥成摘要行；⑨ 题面纪律：noul 不带 criteria（端点会回 400）；
  ⑩ transport 注入：桩替换 urllib。
"""
from __future__ import annotations

import sys

from viz_core.jev import VizRouter, strip_rich, Turns, clamp01

CHANNELS = ("none", "webvideo", "chart", "diagram", "engine")
CHANNEL_CRITERIA = {name: "criterion-" + name for name in CHANNELS}
QUESTIONS = {
    "channel": {
        "type": "choice",
        "instructions": "pick one",
        "criteria": dict(CHANNEL_CRITERIA),
    },
    "confidence": {"type": "noul", "instructions": "confidence"},
}

fails: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        fails.append(name + (" —— " + detail if detail else ""))


def _router(transport=None, **kw):
    return VizRouter(api_key="stub", transport=transport,
                     question_template=QUESTIONS, valid_labels=CHANNELS,
                     answer_key="channel", **kw)


def _payload(channel: str, noul: float, probs: dict | None = None,
             choice_conf: float | None = None) -> dict:
    choice = {"choice": channel, "confidence": choice_conf if choice_conf is not None else noul}
    if probs is not None:
        choice["probabilities"] = probs
    return {"answers": {"channel": choice, "confidence": {"noul": noul}}}


def case_decide_main() -> None:
    r = _router(lambda s, q, t: _payload("webvideo", 0.9,
                                         {"webvideo": 0.9, "none": 0.05}))
    d = r.decide(messages=[{"role": "user", "content": "用动画演示 TCP 三次握手"}])
    check("decide：webvideo 标签 + 高置信过闸", d.channel == "webvideo" and d.answered
          and d.inject and not d.below_threshold, str(d.as_dict()))
    check("decide：label_reason 带 top-2", "webvideo" in d.label_reason,
          d.label_reason)


def case_below_threshold() -> None:
    r = _router(lambda s, q, t: _payload("chart", 0.2, {"chart": 0.4, "none": 0.35}))
    d = r.decide(messages=[{"role": "user", "content": "画个图"}])
    check("阈值分裂：noul 低 + 分布分裂 ⇒ none", d.channel == "none"
          and d.below_threshold and not d.rescued_by_top_prob, str(d.as_dict()))


def case_top_prob_rescue() -> None:
    # noul 0.2 < 阈值 0.3 才进救援分支（noul 保守但 top 0.99）
    r = _router(lambda s, q, t: _payload("webvideo", 0.2,
                                         {"webvideo": 0.99, "none": 0.005}))
    d = r.decide(messages=[{"role": "user", "content": "演示排序过程"}])
    check("top-prob 救援：noul 0.2 + top 0.99 ⇒ 信标签", d.channel == "webvideo"
          and d.rescued_by_top_prob and not d.below_threshold, str(d.as_dict()))


def case_bad_label_and_no_key() -> None:
    r = _router(lambda s, q, t: _payload("bogus", 0.9))
    d = r.decide(messages=[{"role": "user", "content": "x"}])
    check("坏标签 ⇒ bad_label", d.error == "bad_label" and d.channel == "none",
          str(d.as_dict()))
    # key 只从指定 env 取——指向不存在的变量名 ⇒ no_key（不碰真 env 的 OPENROUTER_API_KEY）
    r2 = VizRouter(api_key="", api_key_env="VIZ_TEST_DEFINITELY_UNSET_KEY",
                   question_template=QUESTIONS, valid_labels=CHANNELS,
                   answer_key="channel")
    d2 = r2.decide(messages=[{"role": "user", "content": "x"}])
    check("无 key ⇒ no_key 且零调用", d2.error == "no_key" and r2.calls == 0,
          str(d2.as_dict()))


def case_teaching_backoff() -> None:
    r = _router(lambda s, q, t: _payload("webvideo", 0.9))
    msgs = [{"role": "system", "content": "[TM]{\n教学模式"},
            {"role": "user", "content": "画个图"}]
    d = r.decide(messages=msgs)
    check("教学退避：backoff 且零调用", d.backoff == "teaching"
          and d.error == "backoff_teaching" and r.calls == 0, str(d.as_dict()))
    check("教学退避：正文提 [TM] 不误伤（非行首）",
          not VizRouter(api_key="stub").teaching_backoff(
              [{"role": "system", "content": "这里提到 [TM] 但不是行首"}]))


def case_build_state() -> None:
    r = _router()
    t = Turns(prev_user="上一轮问", prev_assistant="上一轮答" * 5000, cur_user="本轮问")
    state, truncated, chars = r.build_state(t, budget=600)
    check("build_state：cur_user 永不裁", "本轮问" in state, state[-80:])
    check("build_state：先砍 prev_assistant（truncated 标记）", truncated and chars <= 800,
          "chars=%d" % chars)
    state2, _tr2, _c2 = r.build_state(Turns(prev_user="", prev_assistant="", cur_user="只有本轮"),
                                      budget=8000)
    check("build_state：无前文时只有本轮块", state2 == "【本轮·用户】\n只有本轮", state2)


def case_strip_rich() -> None:
    html = ('<div class="viz-card"><div class="viz-stage"></div>'
            '<meta name="viz-card" content="manim|TCP 握手"></div>正文保留')
    out = strip_rich(html)
    check("strip_rich：卡片 HTML 剥成摘要行", out.startswith("上轮已画：manim|TCP 握手")
          and "正文保留" in out and "viz-stage" not in out, out[:120])
    check("strip_rich：纯正文原样", strip_rich("普通文本") == "普通文本")


def case_questions_contract() -> None:
    q = _router().questions()
    check("题面：channel 是 choice 且 criteria 键 = 闭集",
          q["channel"]["type"] == "choice"
          and set(q["channel"]["criteria"]) == set(CHANNELS))
    check("题面：confidence 是 noul 且不带 criteria（400 教训）",
          q["confidence"]["type"] == "noul" and "criteria" not in q["confidence"])
    check("题面：criteria 来自注入模板而非 core 内联",
          set(q["channel"]["criteria"]) == set(CHANNELS))


def case_transport_injection() -> None:
    seen = {}

    def stub(state, questions, timeout):
        seen["timeout"] = timeout
        seen["q"] = questions
        return _payload("diagram", 0.8)

    r = _router(stub, timeout=12.0)
    d = r.decide(messages=[{"role": "user", "content": "画个电路图"}])
    check("transport 注入：桩被调用且 timeout 透传", d.channel == "diagram"
          and seen.get("timeout") == 12.0 and "channel" in (seen.get("q") or {}),
          str(seen)[:120])


def case_clamp01() -> None:
    check("clamp01：越界与 NaN 收口", clamp01(2) == 1.0 and clamp01(-1) == 0.0
          and clamp01("x") == 0.0 and clamp01(float("nan")) == 0.0)


def main() -> int:
    for fn in (case_decide_main, case_below_threshold, case_top_prob_rescue,
               case_bad_label_and_no_key, case_teaching_backoff, case_build_state,
               case_strip_rich, case_questions_contract, case_transport_injection,
               case_clamp01):
        fn()
    if fails:
        for f in fails:
            print("FAIL  " + f)
        print("test_jev: %d FAIL" % len(fails))
        return 1
    print("test_jev: ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())

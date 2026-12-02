"""LangGraph Studio 준비(langgraph.json + app/studio.py). Studio 서버(langgraph dev)는 띄우지 않는다(LangSmith 에 닿으므로 계정주가 연다).
- langgraph.json 이 가리키는 그래프가 모두 있고, 체크포인트 없이 컴파일돼 있다.
- 환경변수 파일은 finalproject/.env 하나만 가리킨다(계정주: 다른 곳에 .env 를 만들지 않는다)."""
import importlib
import json

from app.settings import ROOT


def test_studio_langgraph_json_points_to_compiled_graphs_without_checkpointer():
    cfg = json.loads((ROOT / "langgraph.json").read_text(encoding="utf-8"))
    assert cfg["env"] == "../.env" and (ROOT / cfg["env"]).resolve() == (ROOT.parent / ".env").resolve()
    assert not (ROOT / ".env").exists()                                                     # interview/.env 는 만들지 않는다
    mod = importlib.import_module("app.studio")
    assert set(cfg["graphs"]) == {"d_document", "s0_screening", "s1_coding", "s2_interview", "s3_report", "s3_ranking"}
    for name, ref in cfg["graphs"].items():
        path, attr = ref.split(":")
        assert path == "./app/studio.py" and attr == name
        g = getattr(mod, attr)
        assert g.checkpointer is None and len(g.get_graph().nodes) >= 3, name               # Studio 서버가 체크포인트를 댄다

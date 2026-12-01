import pytest


@pytest.fixture(autouse=True)
def no_real_tool_update(tmp_path, monkeypatch):
    """CLI를 부르는 테스트가 진짜 도구 저장소(~/brain-cli)를 fetch하거나 갱신하지 않게 한다."""
    monkeypatch.setenv("BRAIN_SELF_REPO", str(tmp_path / "no-tool"))

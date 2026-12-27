"""SPA fallback 收敛回归测试（P3）。

验证：
- GET 前端路由返回 index.html；
- 保留前缀（/api 等）GET 未命中直接 404 JSON，不再 307 重定向；
- 保留前缀 POST 未命中返回 404 JSON；
- 已注册的 GET 路径用错方法返回 405，不再被 catch-all 吞成 200 index.html。
"""
from fastapi import FastAPI
from fastapi.testclient import TestClient

from interfaces import main as main_module


def _build_client(tmp_path, monkeypatch) -> TestClient:
    index_html = tmp_path / "index.html"
    index_html.write_text("<html><body>spa-index</body></html>", encoding="utf-8")
    monkeypatch.setattr(main_module, "_INDEX_HTML", index_html)

    app = FastAPI(redirect_slashes=True)

    @app.get("/health")
    async def health():
        return {"status": "healthy"}

    @app.get("/api/v1/ping")
    async def ping():
        return {"ok": True}

    @app.post("/internal/shutdown")
    async def shutdown():
        return {"ok": True}

    main_module._register_spa_fallback(app)
    return TestClient(app)


def test_get_frontend_route_returns_index_html(tmp_path, monkeypatch):
    client = _build_client(tmp_path, monkeypatch)
    resp = client.get("/drama")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert "spa-index" in resp.text


def test_get_unknown_api_path_returns_404_json_without_redirect(tmp_path, monkeypatch):
    client = _build_client(tmp_path, monkeypatch)
    resp = client.get("/api/unknown", follow_redirects=False)
    assert resp.status_code == 404
    assert resp.json() == {"error": "Not Found"}


def test_post_unknown_api_path_returns_404_json(tmp_path, monkeypatch):
    client = _build_client(tmp_path, monkeypatch)
    resp = client.post("/api/unknown")
    assert resp.status_code == 404
    assert resp.json() == {"error": "Not Found"}


def test_post_known_get_only_path_returns_405(tmp_path, monkeypatch):
    client = _build_client(tmp_path, monkeypatch)
    resp = client.post("/health")
    assert resp.status_code == 405


def test_get_known_api_route_still_works(tmp_path, monkeypatch):
    client = _build_client(tmp_path, monkeypatch)
    resp = client.get("/api/v1/ping")
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}


def test_get_post_only_route_returns_405(tmp_path, monkeypatch):
    client = _build_client(tmp_path, monkeypatch)
    resp = client.get("/internal/shutdown")
    assert resp.status_code == 405
    assert "POST" in resp.headers.get("allow", "")


def test_delete_get_only_api_route_returns_405(tmp_path, monkeypatch):
    client = _build_client(tmp_path, monkeypatch)
    resp = client.delete("/api/v1/ping")
    assert resp.status_code == 405
    assert "GET" in resp.headers.get("allow", "")


def test_get_novels_without_trailing_slash_redirects_307(tmp_path, monkeypatch):
    index_html = tmp_path / "index.html"
    index_html.write_text("<html>spa</html>", encoding="utf-8")
    monkeypatch.setattr(main_module, "_INDEX_HTML", index_html)
    app = FastAPI(redirect_slashes=True)

    @app.get("/api/v1/novels/")
    async def list_novels():
        return [{"id": "n1"}]

    main_module._register_spa_fallback(app)
    client = TestClient(app)
    r = client.get("/api/v1/novels?pageSize=5", follow_redirects=False)
    assert r.status_code == 307
    assert r.headers["location"] == "/api/v1/novels/?pageSize=5"
    r2 = client.get("/api/v1/novels")
    assert r2.status_code == 200
    assert r2.json() == [{"id": "n1"}]


def test_post_novels_without_trailing_slash_redirects_307_preserving_body(tmp_path, monkeypatch):
    index_html = tmp_path / "index.html"
    index_html.write_text("<html>spa</html>", encoding="utf-8")
    monkeypatch.setattr(main_module, "_INDEX_HTML", index_html)
    app = FastAPI(redirect_slashes=True)

    @app.post("/api/v1/novels/")
    async def create_novel(payload: dict):
        return {"received": payload}

    main_module._register_spa_fallback(app)
    client = TestClient(app)
    r = client.post("/api/v1/novels", json={"title": "新书"}, follow_redirects=False)
    assert r.status_code == 307
    assert r.headers["location"] == "/api/v1/novels/"
    r2 = client.post("/api/v1/novels", json={"title": "新书"})
    assert r2.status_code == 200
    assert r2.json() == {"received": {"title": "新书"}}

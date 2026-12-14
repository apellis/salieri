"""Session management from the sidebar: rename, delete, flat folders, archive. Also the dev DB migration."""
import importlib
import sqlite3

import pytest
from fastapi.testclient import TestClient

H = {"origin": "http://testserver", "sec-fetch-site": "same-origin"}


@pytest.fixture
def app_mod(tmp_path, monkeypatch):
    monkeypatch.setenv("SALIERI_VAR", str(tmp_path))
    import salieri.app as mod
    mod = importlib.reload(mod)
    yield mod
    importlib.reload(mod)


@pytest.fixture
def client(app_mod):
    return TestClient(app_mod.app)


def new(client):
    return client.post("/api/sessions", headers=H).json()["id"]


def ids(client, **params):
    return [s["id"] for s in client.get("/api/sessions", params=params).json()]


def test_folders_move_and_remove(client):
    a, b = new(client), new(client)
    f = client.post("/api/folders", json={"name": "Ballads"}, headers=H).json()
    g = client.post("/api/folders", json={"name": "Funk"}, headers=H).json()
    assert [x["name"] for x in client.get("/api/folders").json()] == ["Ballads", "Funk"]
    assert client.patch(f"/api/sessions/{a}", json={"folder_id": f["id"]}, headers=H).json()["folder_id"] == f["id"]
    assert client.patch(f"/api/sessions/{a}", json={"folder_id": g["id"]}, headers=H).json()["folder_id"] == g["id"]
    assert client.patch(f"/api/sessions/{a}", json={"folder_id": None}, headers=H).json()["folder_id"] is None
    assert client.patch(f"/api/sessions/{a}", json={"folder_id": "f_nope"}, headers=H).status_code == 404
    client.patch(f"/api/sessions/{b}", json={"folder_id": g["id"]}, headers=H)
    assert client.patch(f"/api/folders/{g['id']}", json={"name": "Grooves"}, headers=H).json()["name"] == "Grooves"
    assert client.delete(f"/api/folders/{g['id']}", headers=H).status_code == 200
    s = {x["id"]: x for x in client.get("/api/sessions").json()}
    assert s[b]["folder_id"] is None  # deleting a folder keeps its sessions
    assert client.post("/api/folders", json={"name": "  "}, headers=H).status_code == 400


def test_archive_hides_from_list_but_search_and_archived_view_find_it(client, app_mod):
    a, b = new(client), new(client)
    app_mod.store.set_session_title(a, "Rainy day waltz")
    client.patch(f"/api/sessions/{a}", json={"archived": True}, headers=H)
    assert a not in ids(client) and b in ids(client)
    assert ids(client, archived=1) == [a]
    assert ids(client, q="waltz") == [a]
    assert client.patch(f"/api/sessions/{a}", json={"archived": "yes"}, headers=H).status_code == 400
    client.patch(f"/api/sessions/{a}", json={"archived": False}, headers=H)
    assert a in ids(client) and ids(client, archived=1) == []


def test_current_session_skips_archived(client):
    a = client.get("/api/sessions/current").json()["id"]
    client.patch(f"/api/sessions/{a}", json={"archived": True}, headers=H)
    assert client.get("/api/sessions/current").json()["id"] != a


def test_rename_sets_title_or_piece_name(client, app_mod):
    a = new(client)
    assert client.patch(f"/api/sessions/{a}", json={"name": "Sketch"}, headers=H).json()["title"] == "Sketch"
    piece = app_mod.store.piece_for_session(a, app_mod.USER)
    client.patch(f"/api/sessions/{a}", json={"name": "Night tune"}, headers=H)
    assert app_mod.store.piece(piece["id"])["name"] == "Night tune"
    assert client.get("/api/sessions").json()[0]["piece_name"] == "Night tune"
    assert client.patch(f"/api/sessions/{a}", json={"name": ""}, headers=H).status_code == 400


def test_delete_removes_session_and_unkept_piece_but_keeps_saved_piece(client, app_mod):
    st = app_mod.store
    a, b = new(client), new(client)
    pa = st.piece_for_session(a, app_mod.USER)["id"]
    pb = st.piece_for_session(b, app_mod.USER)["id"]
    st.commit(pb, {"parts": []}, "kept")
    st.add_message(a, "user", "hello")
    for sid in (a, b):
        assert client.delete(f"/api/sessions/{sid}", headers=H).status_code == 200
    assert st.session(a) is None and st.messages(a) == []
    assert st.piece(pa) is None and st.piece(pb) is not None
    assert client.delete(f"/api/sessions/{a}", headers=H).status_code == 404


def test_delete_stops_a_running_turn(client, app_mod):
    a = new(client)
    jid = app_mod.store.new_job(a, "hi")
    assert client.delete(f"/api/sessions/{a}", headers=H).status_code == 200
    assert app_mod.store.job(jid) is None


def test_endpoints_refuse_cross_site(client):
    a = new(client)
    bad = {"origin": "https://evil.example", "sec-fetch-site": "cross-site"}
    assert client.patch(f"/api/sessions/{a}", json={"archived": True}, headers=bad).status_code == 403
    assert client.delete(f"/api/sessions/{a}", headers=bad).status_code == 403
    assert client.post("/api/folders", json={"name": "x"}, headers=bad).status_code == 403


def test_old_database_gains_folder_and_archive_columns(tmp_path):
    from salieri.store import Store
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.execute("create table sessions (id text primary key, user_id text, created real, updated real, title text, "
               "piece_id text, settings text default '{}')")
    db.execute("insert into sessions values ('s_old','u1',1,1,'Old',null,'{}')")
    db.commit(); db.close()
    st = Store(path)
    s = st.session("s_old")
    assert s["folder_id"] is None and s["archived"] is None
    assert [x["id"] for x in st.sessions("u1")] == ["s_old"]
    st.new_session("u1")  # inserts still work against the migrated table

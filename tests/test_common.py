from unittest.mock import Mock, patch

import pytest
import requests

from common import REQUEST_TIMEOUT, CommonI14YAPI, ConceptIdMissingError

PARAMS = {
    "api_base_url": "https://api.test/v1",
    "organization_id": "CH1",
    "api_get_token_url": "https://token.test",
    "client_key": "k",
    "client_secret": "s",
}


@pytest.fixture
def client():
    with patch.object(CommonI14YAPI, "get_access_token", return_value="Bearer x"):
        c = CommonI14YAPI(PARAMS)
    c.session = Mock()
    return c


def _response(json_value=None, status=200):
    r = Mock()
    r.status_code = status
    r.json.return_value = json_value
    r.raise_for_status.return_value = None
    return r


def test_list_concepts_pages_until_empty(client):
    client.session.get.side_effect = [
        _response({"data": [{"id": "a"}]}),
        _response({"data": [{"id": "b"}]}),
        _response({"data": [{"id": "c"}]}),
        _response({"data": []}),
    ]
    result = client.list_concepts("DV_KT_BEZ_GDE_SNAP", "CH1", page_size=1)
    assert [c["id"] for c in result] == ["a", "b", "c"]
    calls = client.session.get.call_args_list
    assert len(calls) == 4
    assert calls[3].kwargs["params"]["page"] == 4
    assert calls[0].kwargs["params"]["conceptIdentifier"] == "DV_KT_BEZ_GDE_SNAP"
    assert calls[0].kwargs["params"]["publisherIdentifier"] == "CH1"
    headers = calls[0].kwargs["headers"]
    assert headers["Authorization"] == "Bearer x"
    assert headers["Accept"] == "application/json"
    assert "User-Agent" in headers


def test_create_concept_returns_id(client):
    client.session.post.return_value = _response("0a1b2c3d", 201)
    payload = {"name": {"en": "x"}}
    assert client.create_concept(payload) == "0a1b2c3d"
    args, kwargs = client.session.post.call_args
    assert args[0] == "https://api.test/v1/concepts"
    assert kwargs["json"] == {"data": payload}


def test_create_concept_unwraps_data_envelope(client):
    client.session.post.return_value = _response({"data": "0a1b2c3d"}, 201)
    assert client.create_concept({}) == "0a1b2c3d"


@pytest.mark.parametrize("body", [{}, {"data": None}, {"data": {"id": "x"}}, None, ""])
def test_create_concept_rejects_unexpected_response(client, body):
    client.session.post.return_value = _response(body, 201)
    with pytest.raises(ValueError, match="concept id"):
        client.create_concept({})


def test_create_concept_signals_missing_id_distinctly(client):
    client.session.post.return_value = _response({}, 201)
    with pytest.raises(ConceptIdMissingError):
        client.create_concept({})


def test_delete_concept(client):
    client.session.delete.return_value = _response(None, 204)
    client.delete_concept("cid")
    args, kwargs = client.session.delete.call_args
    assert args[0] == "https://api.test/v1/concepts/cid"
    assert kwargs["timeout"] == REQUEST_TIMEOUT


def test_add_codelist_entries_batches(client):
    client.session.post.return_value = _response(None, 201)
    entries = [{"code": str(i)} for i in range(1201)]
    client.add_codelist_entries("cid", entries, batch_size=500)
    calls = client.session.post.call_args_list
    assert [len(c.kwargs["json"]["data"]) for c in calls] == [500, 500, 201]
    assert calls[0].args[0] == "https://api.test/v1/concepts/cid/codelist-entries"


def _valid_to_client(client, put_concept_error=None, locked=True):
    get_data = {
        "id": "cid",
        "system": "x",
        "isLocked": locked,
        "registrationStatus": "Recorded",
        "publicationLevel": "Public",
        "isReplacedBy": None,
        "name": {"en": "n"},
        "validTo": None,
        "publisher": {"identifier": "CH1", "name": {"en": "BFS"}},
    }
    client.session.get.return_value = _response({"data": get_data})
    order = []

    def put(url, **kwargs):
        order.append(("PUT", url, kwargs))
        if url.endswith("/concepts/cid") and put_concept_error:
            raise put_concept_error
        return _response(None)

    client.session.put.side_effect = put
    return order


def test_set_valid_to_puts_concept_input_body(client):
    _valid_to_client(client, locked=False)
    client.set_valid_to("cid", "2025-03-31")
    client.session.get.assert_called_once()
    puts = client.session.put.call_args_list
    assert len(puts) == 1
    assert puts[0].args[0].endswith("/concepts/cid")
    body = puts[0].kwargs["json"]["data"]
    assert body["validTo"] == "2025-03-31"
    assert body["publisher"] == {"identifier": "CH1"}
    for key in ("id", "system", "isLocked", "registrationStatus", "publicationLevel", "isReplacedBy"):
        assert key not in body


def test_set_valid_to_never_touches_the_lock(client):
    _valid_to_client(client, locked=False)
    client.set_valid_to("cid", "2025-03-31")
    assert [c.args[0] for c in client.session.put.call_args_list] == ["https://api.test/v1/concepts/cid"]


def test_export_codelist_entries_unwraps_data(client):
    client.session.get.return_value = _response({"data": [{"code": "1"}]})
    assert client.export_codelist_entries("cid") == [{"code": "1"}]
    assert client.session.get.call_args.args[0].endswith("/concepts/cid/codelist-entries/exports/Json")


def test_export_codelist_entries_accepts_bare_list(client):
    client.session.get.return_value = _response([{"code": "1"}])
    assert client.export_codelist_entries("cid") == [{"code": "1"}]


def test_delete_codelist_entries(client):
    client.session.delete.return_value = _response(None, 204)
    client.delete_codelist_entries("cid")
    assert client.session.delete.call_args.args[0].endswith("/concepts/cid/codelist-entries")


def test_set_valid_to_get_retries_on_401(client):
    _valid_to_client(client)
    ok = client.session.get.return_value
    client.session.get.side_effect = [_http_error(401), ok]
    with patch.object(client, "get_access_token", return_value="Bearer y"):
        client.set_valid_to("cid", "2025-03-31")
    assert client.session.get.call_count == 2


def test_every_request_has_a_timeout(client):
    _valid_to_client(client)
    client.session.post.return_value = _response("cid", 201)
    client.session.get.return_value = _response({"data": [], "isLocked": True})
    client.list_concepts("x", "CH1")
    client.create_concept({})
    client.add_codelist_entries("cid", [{"code": "1"}])
    client.set_registration_status("cid", "Recorded")
    client.set_publication_level("cid", "Public")
    client.set_locked("cid", True)
    client._put_concept("cid", {})
    client.export_codelist_entries("cid")
    client.delete_codelist_entries("cid")
    session = client.session
    calls = (
        session.get.call_args_list
        + session.post.call_args_list
        + session.put.call_args_list
        + session.delete.call_args_list
    )
    assert calls and all(c.kwargs.get("timeout") == REQUEST_TIMEOUT for c in calls)


def test_token_request_has_a_timeout(client):
    client.session.post.return_value = _response({"access_token": "t"})
    client.get_access_token()
    assert client.session.post.call_args.kwargs["timeout"] == REQUEST_TIMEOUT


@pytest.mark.parametrize("method,arg", [("set_registration_status", "Recorded"), ("set_publication_level", "Public")])
def test_status_405_is_tolerated_when_the_concept_already_has_the_value(client, method, arg):
    response = Mock(status_code=405, text="already")
    response.raise_for_status.side_effect = requests.HTTPError(response=response)
    client.session.put.return_value = response
    client.session.get.return_value = _response({"data": {"registrationStatus": "Recorded",
                                                          "publicationLevel": "Public"}})
    getattr(client, method)("cid", arg)
    assert client.session.get.call_args.args[0] == "https://api.test/v1/concepts/cid"


@pytest.mark.parametrize("method,arg", [("set_registration_status", "Superseded"),
                                        ("set_publication_level", "Internal")])
def test_status_405_propagates_when_the_concept_has_another_value(client, method, arg):
    response = Mock(status_code=405, text="refused")
    response.raise_for_status.side_effect = requests.HTTPError(response=response)
    client.session.put.return_value = response
    client.session.get.return_value = _response({"data": {"registrationStatus": "Recorded",
                                                          "publicationLevel": "Public"}})
    with pytest.raises(requests.HTTPError):
        getattr(client, method)("cid", arg)


def test_status_other_error_propagates(client):
    response = Mock(status_code=500, text="err")
    response.raise_for_status.side_effect = requests.HTTPError(response=response)
    client.session.put.return_value = response
    with pytest.raises(requests.HTTPError):
        client.set_registration_status("cid", "Recorded")


def _http_error(status):
    response = Mock(status_code=status, text="err")
    return requests.HTTPError(response=response)


def test_add_codelist_entries_401_retries_only_failing_batch(client):
    ok = _response(None, 201)
    bad = _response(None, 401)
    bad.raise_for_status.side_effect = _http_error(401)
    client.session.post.side_effect = [ok, bad, ok, ok]
    entries = [{"code": str(i)} for i in range(30)]
    with patch.object(client, "get_access_token", return_value="Bearer y") as reauth:
        client.add_codelist_entries("cid", entries, batch_size=10)
    sent = [c.kwargs["json"]["data"][0]["code"] for c in client.session.post.call_args_list]
    assert sent == ["0", "10", "10", "20"]
    reauth.assert_called_once()


def test_set_valid_to_401_on_put_retries_only_the_put(client):
    _valid_to_client(client, locked=False)
    calls = {"n": 0}
    original = client.session.put.side_effect

    def put(url, **kwargs):
        if url.endswith("/concepts/cid"):
            calls["n"] += 1
            if calls["n"] == 1:
                raise _http_error(401)
        return original(url, **kwargs)

    client.session.put.side_effect = put
    with patch.object(client, "get_access_token", return_value="Bearer y"):
        client.set_valid_to("cid", "2025-03-31")
    client.session.get.assert_called_once()
    assert len(client.session.put.call_args_list) == 2


def test_reauth_error_goes_to_logger_with_truncated_body(client, caplog):
    import logging

    err = _http_error(500)
    err.response.text = "x" * 5000
    client.session.get.side_effect = err
    with caplog.at_level(logging.WARNING, logger="harvester.common"), pytest.raises(requests.HTTPError):
        client.list_concepts("id", "CH1")
    assert caplog.records and len(caplog.text) < 1500


def test_list_concepts_stops_on_short_page(client):
    client.session.get.side_effect = [_response({"data": [{"id": "a"}, {"id": "b"}]})]
    assert [c["id"] for c in client.list_concepts("x", "CH1", page_size=3)] == ["a", "b"]
    assert client.session.get.call_count == 1


def test_list_concepts_stops_when_api_repeats_last_page(client):
    full = _response({"data": [{"id": "a"}, {"id": "b"}]})
    client.session.get.side_effect = [full, full, full]
    assert [c["id"] for c in client.list_concepts("x", "CH1", page_size=2)] == ["a", "b"]
    assert client.session.get.call_count == 2


def test_token_failure_reports_status_and_body(client):
    r = _response(None, 401)
    r.text = "invalid_client"
    client.session.post.return_value = r
    with pytest.raises(Exception, match="401.*invalid_client"):
        client.get_access_token()


def test_set_valid_to_sends_contacts_in_input_shape(client):
    _valid_to_client(client, locked=False)
    data = client.session.get.return_value.json.return_value["data"]
    data["responsiblePerson"] = {"id": "p1", "email": "a@b.ch", "firstName": "A"}
    data["responsibleDeputy"] = None
    client.set_valid_to("cid", "2025-03-31")
    body = client.session.put.call_args.kwargs["json"]["data"]
    assert body["responsiblePerson"] == {"email": "a@b.ch"}
    assert body["responsibleDeputy"] is None


def test_recovered_401_is_not_logged_as_an_api_error(client, caplog):
    import logging

    ok = Mock()
    ok.json.return_value = {"data": []}
    client.session.get.side_effect = [_http_error(401), ok]
    with caplog.at_level(logging.WARNING, logger="harvester.common"), patch.object(
        client, "get_access_token", return_value="Bearer y"
    ):
        client.list_concepts("id", "CH1")
    assert caplog.text == ""


def test_failed_retry_after_401_is_logged_once(client, caplog):
    import logging

    client.session.get.side_effect = [_http_error(401), _http_error(500)]
    with caplog.at_level(logging.WARNING, logger="harvester.common"), patch.object(
        client, "get_access_token", return_value="Bearer y"
    ), pytest.raises(requests.HTTPError):
        client.list_concepts("id", "CH1")
    assert len(caplog.records) == 1 and "500" in caplog.text


def test_set_valid_to_sends_tenant_in_input_shape(client):
    _valid_to_client(client, locked=False)
    data = client.session.get.return_value.json.return_value["data"]
    data["tenant"] = {"id": "t1", "identifier": "CH1", "name": {"en": "BFS"}}
    client.set_valid_to("cid", "2025-03-31")
    body = client.session.put.call_args_list[0].kwargs["json"]["data"]
    assert body["tenant"] == {"identifier": "CH1"}


def test_set_valid_to_omits_tenant_when_concept_has_none(client):
    _valid_to_client(client, locked=False)
    client.set_valid_to("cid", "2025-03-31")
    assert "tenant" not in client.session.put.call_args_list[0].kwargs["json"]["data"]


def test_set_valid_to_omits_tenant_when_get_returns_null(client):
    _valid_to_client(client, locked=False)
    client.session.get.return_value.json.return_value["data"]["tenant"] = None
    client.set_valid_to("cid", "2025-03-31")
    assert "tenant" not in client.session.put.call_args_list[0].kwargs["json"]["data"]

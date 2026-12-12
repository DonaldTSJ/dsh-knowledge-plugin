"""Inspect complete model-bound requests in an isolated DSH loop. No external model."""
import json
from concurrent.futures import ThreadPoolExecutor
import time
from pathlib import Path
import sys
import tempfile

from smoke import Harness, MODEL


def write_patch(workspace, model=MODEL):
    patch = workspace / "chat-fixture.yml"
    fixture = Path(__file__).with_name("fixture.mjs").resolve()
    patch.write_text(
        f"- id: local-knowledge\n  config:\n    workspace: '{workspace.as_posix()}'\n"
        f"    model: '{model.as_posix()}'\n    python: '{Path(sys.executable).as_posix()}'\n"
        "- id: agent-default-model\n  config:\n    provider: kb-local-test\n    model: kb-test-model\n"
        "- id: session-title-llm\n  disabled: true\n"
        f"- insert:\n    - id: kb-local-test\n      name: '{fixture.as_posix()}'\n",
        encoding="utf-8",
    )
    return patch


def send(host, session, text="", resume=False):
    body = json.dumps({"id": session, "text": text, "resume": resume}, ensure_ascii=False).encode()
    status, _, response = host.http("POST", "/kb-local-test", body)
    assert status == 200, (status, response.decode()[:1000])
    result = json.loads(response)
    if text:
        assert result.get("last", {}).get("reason", {}).get("kind") == "completed", result.get("last")
        assert result["requests"], "No captured main model requests"
    return result


def run(profile):
    with tempfile.TemporaryDirectory(prefix="dsh-kb-chat-") as tmp:
        patch = write_patch(Path(tmp))
        session = "session-kb-test-one"
        with Harness(patch, profile) as host:
            send(host, session)
            value = host.rpc("chat_scope", sessionId=session)
            assert not value["libraryIds"], value
            note = host.rpc("note_import", libraryId="default", name="设备规程",
                            text="白鹭设备科负责雨量计维护。校验安排在每年二月份，校验码 WJ982。")
            host.rpc("chat_select", sessionId=session, libraryIds=["default"])
            sent = send(host, session, "白鹭设备的校验安排是什么？")
            assert "WJ982" in str(sent["requests"][0]["records"])
            assert {"kb_read", "kb_search", "kb_list"} <= set(sent["requests"][0]["names"])
            proof = host.rpc("chat_evidence", sessionId=session, turn=1)
            assert proof["results"][0]["sourceId"] == note["sourceId"] and proof["results"][0]["cited"]
            print("Real isolated DSH model request and citation verified.")
            follow = send(host, session, "那它的校验码呢？")["requests"][0]
            assert len(follow["records"]) == 1 and follow["records"][0]["source"]["usedHistory"]
            assert "WJ982" in str(follow["records"])
            assert host.rpc("chat_evidence", sessionId=session, turn=1) == proof
            extended = send(host, session, "TOOLS 白鹭设备校验")["requests"]
            assert len(extended) == 3 and all(len(item["records"]) == 1 for item in extended)
            assert len(extended[-1]["toolResults"]) == 2
            for packet in extended[-1]["toolResults"]:
                assert "WJ982" in packet, packet[:400]
                assert json.loads(packet)["results"][0]["ref"].startswith("R")
            tool_proof = host.rpc("chat_evidence", sessionId=session, turn=3)
            assert len(tool_proof["results"]) == 3 and all(hit["cited"] for hit in tool_proof["results"]), tool_proof
            print("Follow-up, multi-step search and read tools, and resolved tool citations verified.")
            alt = host.rpc("library_create", name="隔离库", settings={"embedding": "none"})["library"]["id"]
            host.rpc("note_import", libraryId=alt, name="设备规程", text="白鹭设备的维修周期为十一月，校验码 XY411。")
            host.rpc("chat_select", sessionId=session, libraryIds=[alt])
            switched = send(host, session, "白鹭设备")["requests"][0]
            assert "WJ982" not in str(switched["visible"]) and "XY411" in str(switched["records"])
            assert host.rpc("chat_evidence", sessionId=session, turn=3) == tool_proof
            host.rpc("chat_select", sessionId=session, libraryIds=["default", alt])
            multiple = send(host, session, "UNKNOWN 白鹭设备")["requests"][0]
            assert all(code in str(multiple["records"]) for code in ("XY411", "WJ982"))
            mismatch = host.rpc("chat_evidence", sessionId=session, turn=5)
            assert len(mismatch["results"]) == 2 and "K999" in str(mismatch["warnings"])
            host.rpc("chat_select", sessionId=session, libraryIds=[])
            off = send(host, session, "白鹭设备")["requests"][0]
            assert not off["records"] and all(code not in str(off["visible"]) for code in ("XY411", "WJ982"))
            assert not host.rpc("chat_evidence", sessionId=session, turn=6)["active"]
            assert not host.rpc("history", libraryId="default")["history"]
            host.rpc("chat_retrieve", sessionId=session, query="白鹭设备", libraryIds=["default"], expected=400)
            print("Same-name sources, multiple selection, unmatched reference, unselect and raw RPC denial verified.")
            another = "session-kb-test-two"
            assert not send(host, another, "白鹭设备")["requests"][0]["records"]
            host.rpc("scope_set", type="agent", id=another, libraryIds=[alt])
            grant = host.rpc("chat_scope", sessionId=another, agentPreset="forged")
            assert not grant["bound"] and grant["restricted"] and grant["libraryIds"] == [alt]
            assert [lib["id"] for lib in grant["libraries"]] == [alt]
            host.rpc("chat_select", sessionId=another, libraryIds=["default"], expected=422)
            empty = send(host, another, "黑洞引力波的光谱")["requests"][0]
            assert len(empty["records"]) == 1 and "XY411" not in str(empty["visible"])
            assert host.rpc("chat_evidence", sessionId=another, turn=2)["results"] == []
            host.rpc("chat_select", sessionId=another, libraryIds=[])
            assert not send(host, another, "白鹭设备")["requests"][0]["records"]
            assert host.rpc("chat_select", sessionId=another, inherit=True)["libraryIds"] == [alt]
            assert "XY411" in str(send(host, another, "白鹭设备")["requests"][0]["records"])
            reference = send(host, another, "请展开 [K1]")["requests"][0]["records"][0]
            packet = json.loads(reference["content"][0]["text"].split("\n")[-1])
            assert reference["source"]["usedHistory"] and packet["results"][0]["previousRef"] == "K1"
            assert "XY411" in packet["results"][0]["text"]
            print("Independent sessions, Agent ceiling, explicit off, inheritance and zero-hit verified.")
            with ThreadPoolExecutor(2) as pool:
                first = pool.submit(send, host, session, "DELAY 第一问")
                time.sleep(0.45)
                second = pool.submit(send, host, session, "白鹭设备")
                time.sleep(0.35)
                host.rpc("chat_select", sessionId=session, libraryIds=[alt])
                first.result()
                queued = second.result()["requests"][-1]
                assert queued["text"] == "白鹭设备" and not queued["records"], queued["text"]
            print("Adding a library after submission does not grant it to queued questions.")
        with Harness(patch, profile) as host:
            assert host.rpc("chat_evidence", sessionId=session, turn=1) == proof
            send(host, session, resume=True)
            assert host.rpc("chat_scope", sessionId=session)["libraryIds"] == [alt]
            assert "XY411" in str(send(host, session, "白鹭设备")["requests"][0]["records"])
            host.rpc("library_delete", libraryId=alt)
            gone = send(host, session, "白鹭设备")["requests"][0]
            assert not gone["records"] and "XY411" not in str(gone["visible"])
            print("Cold historical evidence, resumed selection and deleted-library isolation verified.")


if __name__ == "__main__":
    run(sys.argv[1] if len(sys.argv) > 1 else "knowledge-parity-check")

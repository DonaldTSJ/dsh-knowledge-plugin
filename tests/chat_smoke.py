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


def check_write_scope(host, workspace, alt):
    session = "session-kb-test-write"
    send(host, session)
    host.rpc("chat_select", sessionId=session, libraryIds=["default", alt])
    def invoke(tool, **args):
        command = "WRITETEST " + json.dumps({"tool": tool, "args": args}, ensure_ascii=False)
        requests = send(host, session, command)["requests"]
        assert len(requests) == 2 and len(requests[-1]["toolResults"]) == 1, str(requests)[:450]
        return requests[-1]["toolResults"][0]
    local = workspace / "review.md"
    local.write_text("初版演练", encoding="utf8")
    def totals():
        return [host.rpc("source_browse", libraryId=lib)["total"] for lib in ("default", alt)]
    initial = totals()
    assert "多个知识库" in invoke("kb_import", path=local.name)
    assert "多个知识库" in invoke("kb_manage", action="add_note", name="测试", text="仅供演练")
    assert "尚未绑定" in invoke("kb_manage", action="rename", libraryId="denied", name="测试")
    assert "整库重建" in invoke("kb_manage", action="reindex", libraryId=alt)
    assert totals() == initial
    added = json.loads(invoke("kb_import", path=local.name, libraryId=alt))
    assert added["sourceId"]
    local.write_text("二版演练", encoding="utf8")
    assert json.loads(invoke("kb_import", path=local.name, libraryId=alt))["skipped"]
    assert totals() == [initial[0], initial[1]+1]
    assert "初版演练" in host.rpc("source_view", libraryId=alt, sourceId=added["sourceId"])["text"]
    print("DSH tool calls reject ambiguous and out-of-scope writes, require explicit all and preserve the first file.")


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
            assert {"local_kb_read", "local_kb_search", "kb_list"} <= set(sent["requests"][0]["names"])
            if host.with_companion:
                assert {"kb_search", "kb_read"} <= set(sent["requests"][0]["names"])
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
            # Two answers both using K1 must still have distinct, session-scoped copy labels.
            copied = "session-kb-test-copies"
            send(host,copied)
            host.rpc("chat_select",sessionId=copied,libraryIds=["default"])
            send(host,copied,"白鹭设备校验")
            first_ref = host.rpc("chat_evidence",sessionId=copied,turn=1)["results"][0]["copyRef"]
            host.rpc("chat_select",sessionId=copied,libraryIds=[alt])
            send(host,copied,"白鹭设备校验")
            next_ref = host.rpc("chat_evidence",sessionId=copied,turn=2)["results"][0]["copyRef"]
            assert first_ref != next_ref
            host.rpc("chat_select",sessionId=copied,libraryIds=["default",alt])
            original = send(host,copied,"请核对 " + first_ref)["requests"][0]["records"][0]
            cited = json.loads(original["content"][0]["text"].split("\n")[-1])["results"][0]
            assert cited["previousRef"]=="K1" and "WJ982" in cited["text"],cited
            denied = send(host,another,"请核对 " + first_ref)["requests"][0]["records"][0]
            invalid = json.loads(denied["content"][0]["text"].split("\n")[-1])
            assert "无法" in str(invalid["warnings"]) and all("previousRef" not in item for item in invalid["results"])
            print("Copied references remain pinned to their original session and answer.")
            check_write_scope(host,Path(tmp),alt)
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

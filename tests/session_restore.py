"""Exercise knowledge selection on a persisted session before DSH resumes its Agent."""
from pathlib import Path
import sys
import tempfile

from chat_smoke import send, write_patch
from smoke import Harness


def run(profile):
    session = "session-kb-test-before-resume"
    with tempfile.TemporaryDirectory(prefix="kb-before-resume-") as root:
        patch = write_patch(Path(root))
        with Harness(patch, profile) as host:
            send(host, session, "离线会话恢复验证")
            lib = host.rpc("library_create", name="会话专用库", settings={"embedding": {"kind": "none"}})["library"]["id"]
            host.rpc("scope_set", type="agent", id=session, libraryIds=[lib])
            host.rpc("scope_set", type="agent", id="forged", libraryIds=[])
            host.rpc("chat_select", sessionId=session, libraryIds=[lib])
        with Harness(patch, profile) as host:
            # Deliberately issue the same RPC as the composer before send(..., resume=True).
            scope = host.rpc("chat_scope", sessionId=session, agentPreset="forged")
            assert scope["bound"] and scope["restricted"] and scope["libraryIds"] == [lib], scope
            assert [item["id"] for item in scope["libraries"]] == [lib]
            host.rpc("chat_select", sessionId=session, libraryIds=["default"], expected=422)
            assert host.rpc("chat_select", sessionId=session, libraryIds=[])["libraryIds"] == []
            assert host.rpc("chat_select", sessionId=session, inherit=True)["libraryIds"] == [lib]
            assert host.rpc("chat_select", sessionId=session, libraryIds=[lib])["bound"]
            print("PASS persisted selection before resume, agent restriction, clear and inherit", flush=True)
            send(host, session, resume=True)
            assert host.rpc("chat_scope", sessionId=session)["libraryIds"] == [lib]
            print("PASS selection after resume", flush=True)


if __name__ == "__main__":
    run(sys.argv[1] if len(sys.argv) > 1 else "kbtest")

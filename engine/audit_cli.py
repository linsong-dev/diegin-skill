# -*- coding: utf-8 -*-
"""[v1.3.1 S3] 审计事件写入口（供钩子/引擎旁路调用）。

用法:
  python engine\\audit_cli.py emit <event_type> <source> <target> [--severity info] [--extra '<json>'] [--msg '<文本>']
  python engine\\audit_cli.py emit-b64 <base64(JSON)>   # 钩子用：PS 5.1 传原生参数不转义内嵌双引号
  python engine\\audit_cli.py counter          # 只读当前全局 event_seq
  python engine\\audit_cli.py backfill         # 给 pending_S3 事件补序号（幂等）

为什么单独一个 CLI：钩子（PowerShell）里没法直接调 Shalou 原子计数器；
本文件不在受保护面（rule_protect_diegin_engine_rules 覆盖的是 engine\\evo\\rules\\、
engine\\evo\\rule_engine、engine\\evo\\arbiter、engine\\call_diegin），
故钩子只需一行 `& $pythonExe engine\\audit_cli.py emit ...` 即可接入 §4.4 契约。
"""
import os
import sys
import json
import base64

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from evo import audit_v131 as A   # noqa: E402


def main(argv):
    mode = argv[1] if len(argv) > 1 else ""
    if mode == "emit-b64":
        # [S3b] 钩子专用入口：PS 5.1 传原生参数时不会转义内嵌双引号，
        # 直接传 JSON 会被拆成多段；改为 base64（仅含 [A-Za-z0-9+/=]）可无损穿过。
        if len(argv) < 3:
            print(json.dumps({"ack": False, "error_code": "ARGS",
                              "usage": "emit-b64 <base64(json)>"}, ensure_ascii=False))
            return 2
        try:
            payload = json.loads(base64.b64decode(argv[2]).decode("utf-8"))
        except Exception as e:
            print(json.dumps({"ack": False, "error_code": "BAD_PAYLOAD",
                              "detail": str(e)}, ensure_ascii=False))
            return 2
        r = A.write_audit(payload.get("event_type"), payload.get("source"),
                          payload.get("target"), severity=payload.get("severity", "info"),
                          user_visible=payload.get("user_visible", True),
                          actor=payload.get("actor", "governor"),
                          extra=payload.get("extra"),
                          audit_log_message=payload.get("msg"))
        print(json.dumps(r, ensure_ascii=False))
        return 0 if r.get("ack") else 1
    if mode == "emit":
        if len(argv) < 5:
            print(json.dumps({"ack": False, "error_code": "ARGS",
                              "usage": "emit <event_type> <source> <target>"}, ensure_ascii=False))
            return 2
        et, source, target = argv[2], argv[3], argv[4]
        sev, extra, msg = "info", None, None
        i = 5
        while i < len(argv):
            if argv[i] == "--severity" and i + 1 < len(argv):
                sev = argv[i + 1]; i += 2
            elif argv[i] == "--extra" and i + 1 < len(argv):
                try: extra = json.loads(argv[i + 1])
                except Exception: extra = {"raw": argv[i + 1]}
                i += 2
            elif argv[i] == "--msg" and i + 1 < len(argv):
                msg = argv[i + 1]; i += 2
            else:
                i += 1
        r = A.write_audit(et, source, target, severity=sev, extra=extra, audit_log_message=msg)
        print(json.dumps(r, ensure_ascii=False))
        return 0 if r.get("ack") else 1
    if mode == "counter":
        print(json.dumps({"event_seq": A.peek_event_seq()}, ensure_ascii=False))
        return 0
    if mode == "backfill":
        print(json.dumps(A.backfill_event_seq(), ensure_ascii=False))
        return 0
    if mode == "enum":
        print(json.dumps({"count": len(A.EVENT_TYPES), "event_type": A.EVENT_TYPES,
                          "fields": A.AUDIT_FIELDS}, ensure_ascii=False))
        return 0
    print(json.dumps({"ack": False, "error_code": "UNKNOWN_MODE", "mode": mode}, ensure_ascii=False))
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))

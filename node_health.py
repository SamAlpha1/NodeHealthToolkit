#!/usr/bin/env python3
"""Linux node health reporter with optional EVM JSON-RPC check."""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import time
from pathlib import Path
from typing import Any
from urllib import parse, request

MAX_RESPONSE_BYTES = 1_048_576


def read_meminfo() -> dict[str, int]:
    data: dict[str, int] = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        parts = value.strip().split()
        if not parts:
            continue
        amount = int(parts[0])
        if len(parts) > 1 and parts[1].lower() == "kb":
            amount *= 1024
        data[key] = amount
    return data


def read_uptime() -> float:
    return float(Path("/proc/uptime").read_text().split()[0])


def parse_network_totals(text: str) -> tuple[int, int]:
    rx = 0
    tx = 0
    lines = text.splitlines()[2:]
    for line in lines:
        if ":" not in line:
            continue
        _iface, values = line.split(":", 1)
        fields = values.split()
        if len(fields) >= 9:
            try:
                received = int(fields[0])
                transmitted = int(fields[8])
            except ValueError:
                continue
            if received < 0 or transmitted < 0:
                continue
            rx += received
            tx += transmitted
    return rx, tx


def read_network_totals() -> tuple[int, int]:
    return parse_network_totals(Path("/proc/net/dev").read_text())


def rpc_call(url: str, method: str, params: list[Any], timeout: float) -> Any:
    try:
        parsed_url = parse.urlsplit(url)
        hostname = parsed_url.hostname
        port = parsed_url.port
    except (TypeError, ValueError) as exc:
        raise ValueError("RPC URL is malformed") from exc
    if parsed_url.scheme not in {"http", "https"} or not hostname:
        raise ValueError("RPC URL must be an absolute HTTP(S) URL with a hostname")
    if parsed_url.username is not None or parsed_url.password is not None:
        raise ValueError("RPC URL must not embed credentials")
    if parsed_url.fragment or any(char.isspace() for char in url):
        raise ValueError("RPC URL must not contain fragments or whitespace")
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("RPC URL port must be between 1 and 65535")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be a finite positive number")
    if not isinstance(method, str) or not method or not isinstance(params, list):
        raise ValueError("JSON-RPC method and params are invalid")
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    req = request.Request(url, data=payload, headers={"Content-Type": "application/json", "User-Agent": "NodeHealthToolkit/1.0"})
    with request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise RuntimeError("RPC response exceeds the 1 MiB safety limit")
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("RPC endpoint returned invalid JSON") from exc
    if not isinstance(body, dict) or body.get("jsonrpc") != "2.0" or type(body.get("id")) is not int or body.get("id") != 1:
        raise RuntimeError("Invalid JSON-RPC response envelope")
    if body.get("error") is not None:
        error = body["error"]
        if not isinstance(error, dict) or isinstance(error.get("code"), bool) or not isinstance(error.get("code"), int) or not isinstance(error.get("message"), str):
            raise RuntimeError("Invalid JSON-RPC error object")
        message = " ".join(error["message"].split())[:512]
        raise RuntimeError(f"JSON-RPC error {error['code']}: {message}")
    if "result" not in body:
        raise RuntimeError("JSON-RPC response is missing result")
    return body["result"]


def parse_quantity(value: Any, field: str) -> int:
    """Parse a canonical JSON-RPC QUANTITY."""
    import re
    if not isinstance(value, str) or re.fullmatch(r"0x(?:0|[1-9a-fA-F][0-9a-fA-F]*)", value) is None:
        raise ValueError(f"{field} must be a valid 0x-prefixed JSON-RPC quantity")
    return int(value[2:], 16)


def safe_rpc_endpoint(url: str) -> str:
    try:
        parsed = parse.urlsplit(url)
        host = parsed.hostname or "unknown"
        port = parsed.port
    except (TypeError, ValueError):
        return "[invalid RPC endpoint]"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"{parsed.scheme}://{host}" + (f":{port}" if port else "") + "/"


def rpc_health(url: str, timeout: float) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        chain_id = parse_quantity(rpc_call(url, "eth_chainId", [], timeout), "eth_chainId")
        block = parse_quantity(rpc_call(url, "eth_blockNumber", [], timeout), "eth_blockNumber")
        return {
            "healthy": True,
            "chain_id": chain_id,
            "block_number": block,
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
            "error": None,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "healthy": False,
            "chain_id": None,
            "block_number": None,
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
            "error": str(exc).replace(url, safe_rpc_endpoint(url)),
        }


def human_bytes(value: int) -> str:
    units = ["B", "KiB", "MiB", "GiB", "TiB"]
    amount = float(value)
    for unit in units:
        if amount < 1024 or unit == units[-1]:
            return f"{amount:.2f} {unit}"
        amount /= 1024
    return f"{value} B"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Report Linux node health and optional EVM RPC status.")
    parser.add_argument("--disk-path", default="/", help="Filesystem path to inspect.")
    parser.add_argument("--rpc", default=os.getenv("RPC_URL"), help="Optional EVM JSON-RPC URL.")
    parser.add_argument("--timeout", type=float, default=10.0)
    parser.add_argument("--json", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.rpc and (isinstance(args.timeout, bool) or not math.isfinite(args.timeout) or args.timeout <= 0):
        raise SystemExit("--timeout must be a finite number greater than zero.")
    if os.name != "posix" or not Path("/proc/meminfo").exists():
        raise SystemExit("NodeHealthToolkit currently targets Linux systems with /proc.")

    mem = read_meminfo()
    disk = shutil.disk_usage(args.disk_path)
    rx, tx = read_network_totals()
    load1, load5, load15 = os.getloadavg()
    total_mem = mem.get("MemTotal", 0)
    available_mem = mem.get("MemAvailable", mem.get("MemFree", 0))
    used_mem = max(0, total_mem - available_mem)
    swap_total = mem.get("SwapTotal", 0)
    swap_free = mem.get("SwapFree", 0)

    report: dict[str, Any] = {
        "cpu_count": os.cpu_count(),
        "load_average": {"1m": load1, "5m": load5, "15m": load15},
        "uptime_seconds": read_uptime(),
        "memory": {
            "total_bytes": total_mem,
            "used_bytes": used_mem,
            "available_bytes": available_mem,
            "used_percent": round((used_mem / total_mem * 100), 2) if total_mem else None,
        },
        "swap": {
            "total_bytes": swap_total,
            "used_bytes": max(0, swap_total - swap_free),
        },
        "disk": {
            "path": args.disk_path,
            "total_bytes": disk.total,
            "used_bytes": disk.used,
            "free_bytes": disk.free,
            "used_percent": round((disk.used / disk.total * 100), 2) if disk.total else None,
        },
        "network": {"received_bytes": rx, "transmitted_bytes": tx},
        "rpc": rpc_health(args.rpc, args.timeout) if args.rpc else None,
    }

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"CPU: {report['cpu_count']} cores | load: {load1:.2f} {load5:.2f} {load15:.2f}")
        print(f"Uptime: {report['uptime_seconds']:.0f}s")
        print(f"Memory: {human_bytes(used_mem)} / {human_bytes(total_mem)} ({report['memory']['used_percent']}%)")
        print(f"Disk {args.disk_path}: {human_bytes(disk.used)} / {human_bytes(disk.total)} ({report['disk']['used_percent']}%)")
        print(f"Network: RX {human_bytes(rx)} | TX {human_bytes(tx)}")
        if report["rpc"]:
            rpc = report["rpc"]
            state = "OK" if rpc["healthy"] else "FAIL"
            print(f"RPC: {state} | chain={rpc['chain_id']} | block={rpc['block_number']} | latency={rpc['latency_ms']}ms")
            if rpc["error"]:
                print(f"RPC error: {rpc['error']}")
    return 0 if not report["rpc"] or report["rpc"]["healthy"] else 2


if __name__ == "__main__":
    raise SystemExit(main())

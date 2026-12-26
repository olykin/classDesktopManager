# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors
"""发布端离线签名工具：生成 RSA 密钥、为更新用的 SHA-256 清单签名。

用法（在仓库根目录执行）：
    python tools/release_sign.py keygen
        首次使用：在仓库之外生成私钥（默认 %USERPROFILE%\\.classDesktopManager-release\\private_key.json），
        并打印需要内置到 src/dsr/update.py 的公钥常量。
    python tools/release_sign.py sign --version v2.0.5 --exe dist/classDesktopManager.exe --out-dir dist
        为发布产物生成 dist/SHA256SUMS.txt 与 dist/SHA256SUMS.sig，两个文件都要随 Release 一起上传。
    python tools/release_sign.py verify --version v2.0.5 --exe dist/classDesktopManager.exe --out-dir dist
        用内置公钥自检（发布前确认签名能被客户端接受）。

私钥只保存在仓库外，绝不要提交到仓库或随 Release 上传。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import secrets
import sys

MANIFEST_NAME = "SHA256SUMS.txt"
SIGNATURE_NAME = "SHA256SUMS.sig"
EXE_NAME = "classDesktopManager.exe"
MANIFEST_HEADER = "# classDesktopManager release manifest v1"
_TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
# PKCS#1 v1.5 的 SHA-256 DigestInfo DER 前缀
_SHA256_DER = bytes.fromhex("3031300d060960864801650304020105000420")
_SMALL_PRIMES = (3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37, 41, 43, 47, 53, 59, 61, 67, 71,
                 73, 79, 83, 89, 97)


def default_key_path():
    """私钥默认位置：用户目录下、仓库之外。"""
    return os.path.join(os.path.expanduser("~"), ".classDesktopManager-release", "private_key.json")


def normalize_tag(version):
    s = str(version or "").strip()
    if not s:
        return ""
    if not s.lower().startswith("v"):
        s = "v" + s
    return s if _TAG_RE.match(s) else ""


def sha256_file(path, chunk_size=1024 * 1024):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


# ------------------------------------------------------------------ RSA 密钥
def _is_probable_prime(n, rounds=24):
    if n < 2:
        return False
    for p in _SMALL_PRIMES:
        if n == p:
            return True
        if n % p == 0:
            return False
    # write n-1 = d * 2^s
    d = n - 1
    s = 0
    while d % 2 == 0:
        d //= 2
        s += 1
    for _ in range(rounds):
        a = secrets.randbelow(n - 3) + 2
        x = pow(a, d, n)
        if x == 1 or x == n - 1:
            continue
        for _ in range(s - 1):
            x = pow(x, 2, n)
            if x == n - 1:
                break
        else:
            return False
    return True


def _gen_prime(bits):
    while True:
        cand = secrets.randbits(bits) | (1 << (bits - 1)) | 1
        if _is_probable_prime(cand):
            return cand


def generate_key(bits=2048, e=65537):
    """生成 RSA 私钥（JSON 可序列化 dict）。bits 仅用于测试时加速，正式发布请用 2048。"""
    half = bits // 2
    while True:
        p = _gen_prime(half)
        q = _gen_prime(bits - half)
        if p == q:
            continue
        n = p * q
        if n.bit_length() != bits:
            continue
        phi = (p - 1) * (q - 1)
        if phi % e == 0:
            continue
        try:
            d = pow(e, -1, phi)
        except ValueError:
            continue
        return {"algorithm": "RSA-PKCS1v15-SHA256", "bits": bits, "n": format(n, "x"), "e": e, "d": format(d, "x")}


def load_key(path=None):
    with open(path or default_key_path(), "r", encoding="utf-8") as f:
        key = json.load(f)
    return {"n": int(key["n"], 16), "e": int(key["e"]), "d": int(key["d"], 16)}


def public_key_tuple(key):
    if isinstance(key, dict):
        return int(key["n"], 16) if isinstance(key["n"], str) else int(key["n"]), int(key["e"])
    return int(key[0]), int(key[1])


# ------------------------------------------------------------------ 签名
def _pkcs1_v15_sha256_encoded(data, k):
    t = _SHA256_DER + hashlib.sha256(data).digest()
    if k < len(t) + 11:
        raise ValueError("RSA key too short")
    return b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t


def sign_bytes(data, key):
    """对 data 做 SHA-256 + RSA PKCS#1 v1.5 签名，返回 base64 文本。"""
    n = int(key["n"], 16) if isinstance(key["n"], str) else int(key["n"])
    d = int(key["d"], 16) if isinstance(key["d"], str) else int(key["d"])
    k = (n.bit_length() + 7) // 8
    em = _pkcs1_v15_sha256_encoded(data, k)
    sig = pow(int.from_bytes(em, "big"), d, n).to_bytes(k, "big")
    return base64.b64encode(sig).decode("ascii")


def verify_bytes(data, signature_b64, public_key):
    """用公钥校验签名（测试与发布前自检用，与客户端 update._rsa_verify 算法一致）。"""
    n, e = public_key_tuple(public_key)
    try:
        sig = base64.b64decode("".join(str(signature_b64).split()), validate=True)
    except Exception:
        return False
    k = (n.bit_length() + 7) // 8
    if len(sig) != k:
        return False
    s = int.from_bytes(sig, "big")
    if s >= n:
        return False
    em = pow(s, e, n).to_bytes(k, "big")
    try:
        expected = _pkcs1_v15_sha256_encoded(data, k)
    except ValueError:
        return False
    return em == expected


def build_manifest(exe_path, version):
    """生成清单文本：版本行 + 安装包 SHA-256（每行一条）。"""
    tag = normalize_tag(version)
    if not tag:
        raise ValueError("版本号必须是 vX.Y.Z 形式：%r" % (version,))
    digest = sha256_file(exe_path)
    return "%s\nversion=%s\n%s  %s\n" % (MANIFEST_HEADER, tag, digest, EXE_NAME)


def parse_manifest(text):
    """解析清单文本 -> {"version": "vX.Y.Z", "files": {文件名: sha256}}；格式不对抛 ValueError。"""
    if isinstance(text, (bytes, bytearray)):
        text = text.decode("utf-8")
    version = ""
    files = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("version="):
            version = normalize_tag(line.split("=", 1)[1])
            continue
        m = re.match(r"^([0-9a-fA-F]{64})\s+\*?(\S.+)$", line)
        if not m:
            raise ValueError("bad manifest line")
        files[m.group(2).strip()] = m.group(1).lower()
    if not version or not files:
        raise ValueError("manifest missing version or files")
    return {"version": version, "files": files}


def sign_manifest(manifest_text, key):
    """对清单原文（UTF-8 字节）签名，返回 base64 文本。"""
    data = manifest_text.encode("utf-8") if isinstance(manifest_text, str) else manifest_text
    return sign_bytes(data, key)


def write_release_signature(exe_path, version, key, out_dir):
    """写出 MANIFEST_NAME 与 SIGNATURE_NAME 到 out_dir，返回 (manifest_path, sig_path)。"""
    manifest = build_manifest(exe_path, version)
    sig = sign_manifest(manifest, key)
    os.makedirs(out_dir, exist_ok=True)
    manifest_path = os.path.join(out_dir, MANIFEST_NAME)
    sig_path = os.path.join(out_dir, SIGNATURE_NAME)
    with open(manifest_path, "wb") as f:
        f.write(manifest.encode("utf-8"))
    with open(sig_path, "w", encoding="ascii", newline="\r\n") as f:
        f.write(sig + "\n")
    return manifest_path, sig_path


def verify_release_files(exe_path, version, out_dir, public_key):
    """发布前自检：用公钥校验 out_dir 里的清单签名与 exe 哈希。返回 (ok, 原因)。"""
    try:
        with open(os.path.join(out_dir, MANIFEST_NAME), "rb") as f:
            manifest = f.read()
        with open(os.path.join(out_dir, SIGNATURE_NAME), "r", encoding="ascii") as f:
            sig = f.read()
    except OSError as e:
        return False, "读取清单或签名失败：%s" % e
    if not verify_bytes(manifest, sig, public_key):
        return False, "签名验证失败"
    try:
        parsed = parse_manifest(manifest)
    except ValueError as e:
        return False, "清单格式不正确：%s" % e
    if parsed["version"] != normalize_tag(version):
        return False, "清单版本与期望版本不一致"
    expected = parsed["files"].get(EXE_NAME, "")
    if not expected or expected != sha256_file(exe_path):
        return False, "安装包 SHA-256 与清单不一致"
    return True, ""


# ------------------------------------------------------------------ 命令行
def main(argv=None):
    ap = argparse.ArgumentParser(description="classDesktopManager 发布签名工具")
    sub = ap.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("keygen", help="生成 RSA 私钥（保存在仓库之外）")
    g.add_argument("--key", default=default_key_path(), help="私钥输出路径")
    g.add_argument("--bits", type=int, default=2048)
    g.add_argument("--force", action="store_true", help="允许覆盖已有私钥")

    s = sub.add_parser("sign", help="为 exe 生成并签名 SHA-256 清单")
    s.add_argument("--version", required=True)
    s.add_argument("--exe", default=os.path.join("dist", EXE_NAME))
    s.add_argument("--out-dir", default="dist")
    s.add_argument("--key", default=default_key_path())

    v = sub.add_parser("verify", help="用内置公钥校验签名产物")
    v.add_argument("--version", required=True)
    v.add_argument("--exe", default=os.path.join("dist", EXE_NAME))
    v.add_argument("--out-dir", default="dist")

    args = ap.parse_args(argv)
    if args.cmd == "keygen":
        if os.path.exists(args.key) and not args.force:
            print("私钥已存在，未覆盖：%s（确需重建请加 --force，并记得更新内置公钥）" % args.key)
            return 1
        os.makedirs(os.path.dirname(os.path.abspath(args.key)), exist_ok=True)
        key = generate_key(bits=args.bits)
        with open(args.key, "w", encoding="utf-8") as f:
            json.dump(key, f, indent=2)
        try:
            os.chmod(args.key, 0o600)
        except OSError:
            pass
        n = int(key["n"], 16)
        print("私钥已保存：%s" % args.key)
        print("请妥善离线备份，不要提交到仓库。把下面的公钥填入 src/dsr/update.py：")
        print("_PUBLIC_KEY_N = 0x%s" % format(n, "x"))
        print("_PUBLIC_KEY_E = %d" % key["e"])
        return 0
    if args.cmd == "sign":
        key = load_key(args.key)
        mp, sp = write_release_signature(args.exe, args.version, key, args.out_dir)
        print("已生成清单：%s" % mp)
        print("已生成签名：%s" % sp)
        return 0
    if args.cmd == "verify":
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        sys.path.insert(0, os.path.join(here, "src"))
        from dsr import update  # noqa: E402
        ok, reason = verify_release_files(args.exe, args.version, args.out_dir,
                                          (update._PUBLIC_KEY_N, update._PUBLIC_KEY_E))
        print("校验通过" if ok else "校验失败：%s" % reason)
        return 0 if ok else 1
    return 2


if __name__ == "__main__":
    sys.exit(main())

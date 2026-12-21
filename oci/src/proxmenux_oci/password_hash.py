"""Argon2id password hashes in the PHC format, for applications that take the
hash of their login password and whose image has no tool to make it.

The hash comes from the OpenSSL of the host, through its library so that the
password never shows in a command line. Argon2 arrived in OpenSSL 3.2, and
Proxmox VE 9.1, the first release with OCI containers, ships OpenSSL 3.5."""
from __future__ import annotations

import base64
import ctypes
import ctypes.util
import secrets

# The minimum OWASP recommends for Argon2id, and the default of the Rust
# argon2 crate many applications verify with.
MEMORY_KIB = 19456
PASSES = 2
LANES = 1
HASH_BYTES = 32

_UNSIGNED_INTEGER = 2
_OCTET_STRING = 5
_UNMODIFIED = ctypes.c_size_t(-1).value


class _Param(ctypes.Structure):
    _fields_ = [("key", ctypes.c_char_p), ("data_type", ctypes.c_uint), ("data", ctypes.c_void_p),
                ("data_size", ctypes.c_size_t), ("return_size", ctypes.c_size_t)]


def _library():
    # The engine runs on Proxmox hosts; other systems may refuse a direct load.
    for name in ("libcrypto.so.3", ctypes.util.find_library("crypto")):
        if not name or ".so" not in name:
            continue
        try:
            library = ctypes.CDLL(name)
        except OSError:
            continue
        if hasattr(library, "EVP_KDF_fetch"):
            return library
    raise RuntimeError("OpenSSL 3 is not available to hash the password")


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode().rstrip("=")


def argon2id(password: str, salt: bytes | None = None) -> str:
    """The `$argon2id$v=19$m=...,t=...,p=...$salt$hash` string of `password`."""
    salt = salt if salt is not None else secrets.token_bytes(16)
    library = _library()
    library.EVP_KDF_fetch.restype = ctypes.c_void_p
    library.EVP_KDF_fetch.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
    library.EVP_KDF_CTX_new.restype = ctypes.c_void_p
    library.EVP_KDF_CTX_new.argtypes = [ctypes.c_void_p]
    library.EVP_KDF_derive.restype = ctypes.c_int
    library.EVP_KDF_derive.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]
    library.EVP_KDF_CTX_free.argtypes = [ctypes.c_void_p]
    library.EVP_KDF_free.argtypes = [ctypes.c_void_p]
    kdf = library.EVP_KDF_fetch(None, b"ARGON2ID", None)
    if not kdf:
        raise RuntimeError("The OpenSSL of the host has no Argon2id")
    context = library.EVP_KDF_CTX_new(kdf)
    try:
        if not context:
            raise RuntimeError("OpenSSL could not prepare the Argon2id hash")
        secret = ctypes.create_string_buffer(password.encode(), len(password.encode()))
        salt_buffer = ctypes.create_string_buffer(salt, len(salt))
        numbers = {name: ctypes.c_uint32(value) for name, value in
                   (("iter", PASSES), ("memcost", MEMORY_KIB), ("lanes", LANES), ("threads", 1))}
        params = (_Param * (3 + len(numbers)))()
        params[0] = _Param(b"pass", _OCTET_STRING, ctypes.cast(secret, ctypes.c_void_p), len(secret), _UNMODIFIED)
        params[1] = _Param(b"salt", _OCTET_STRING, ctypes.cast(salt_buffer, ctypes.c_void_p), len(salt_buffer),
                           _UNMODIFIED)
        for index, (name, value) in enumerate(numbers.items(), start=2):
            params[index] = _Param(name.encode(), _UNSIGNED_INTEGER, ctypes.cast(ctypes.pointer(value), ctypes.c_void_p),
                                   ctypes.sizeof(value), _UNMODIFIED)
        params[-1] = _Param(None, 0, None, 0, 0)
        output = ctypes.create_string_buffer(HASH_BYTES)
        if library.EVP_KDF_derive(context, output, HASH_BYTES, params) != 1:
            raise RuntimeError("OpenSSL could not make the Argon2id hash")
        ctypes.memset(secret, 0, len(secret))
        return (f"$argon2id$v=19$m={MEMORY_KIB},t={PASSES},p={LANES}"
                f"${_b64(salt)}${_b64(output.raw)}")
    finally:
        if context:
            library.EVP_KDF_CTX_free(context)
        library.EVP_KDF_free(kdf)

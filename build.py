"""Rebuild the SBF binary with an existing Anza platform-tools/llvm/bin folder."""
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
import os

p = ArgumentParser()
p.add_argument("--bin", required=True, type=Path, help="Anza platform-tools/llvm/bin")
p.add_argument("--test-only", action="store_true",help="Build incompatible simulated valuation fixture for local/devnet tests")
args = p.parse_args()
folder = args.bin.resolve()
suffix = ".exe" if os.name == "nt" else ""
base = Path(__file__).resolve().parent
target="goat-test-only.so" if args.test_only else "goat.so"
flags=["-DTEST_ONLY=1"] if args.test_only else []
with TemporaryDirectory() as tmp:
    obj = Path(tmp) / "goat.o"
    run([folder / ("clang" + suffix), "-target", "sbf", "-mcpu=v3", "-DSOL_SBFV2", "-O2", "-ffreestanding", "-std=c17",
         "-Wall", "-Werror", "-isystem", "sdk/inc", "-fno-pic", *flags, "-c", "goat.c", "-o", obj],
         cwd=base, check=True)
    run([folder / ("ld.lld" + suffix), "-static", "--entry", "entrypoint", "--strip-all",
         "-T", "sdk/sbf-v3.ld", "-o", target, obj], cwd=base, check=True)
binary = (base / target).read_bytes()
print(target, len(binary), "bytes, sha256", sha256(binary).hexdigest())

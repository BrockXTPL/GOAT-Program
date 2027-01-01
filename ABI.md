# GOAT vault interface

## Build and verify

Use Python 3.12, the pinned requirements, and the LLVM tools from [Anza platform-tools v1.59](https://github.com/anza-xyz/platform-tools/releases/tag/v1.59). Run these commands from this folder after extracting the platform tools outside the source tree. Change the --bin directory to match the location of clang and ld.lld. The build targets sBPF v3.

```powershell
python -m venv ..\goat-env
..\goat-env\Scripts\python.exe -m pip install -r requirements.txt
..\goat-env\Scripts\python.exe build.py --bin ..\platform-tools\llvm\bin
..\goat-env\Scripts\python.exe build.py --bin ..\platform-tools\llvm\bin --test-only
..\goat-env\Scripts\python.exe -B -m unittest discover -v
Get-FileHash -Algorithm SHA256 goat.so,goat-test-only.so
```

- **goat.so** uses on-chain pricing. Its state version is 1. It rejects caller-supplied valuations and slots.
- **goat-test-only.so** is a separate build with synthetic signed observations and state version 2. The test client aliases ELF to TEST_ELF. This fixture is intended for isolated tests. Never use it with actual holdings.
- Local tests exercise real token instructions against LiteSVM. Public deployment evidence for one build cannot establish that another build ran on that cluster.

## Instructions

Each instruction starts with one unsigned byte. Init and settle are exactly one byte. No instruction transfers vault tokens to a user.

| Byte | Purpose | Account count | Remaining bytes |
|---:|---|---:|---|
| 0 | Bind state, keeper, mint and vault | 7 | None |
| 1 | Observe and settle, on-chain build | 12 | None |
| 1 | Observe and settle, test build | 7 | Little-endian u64 slot, u64 whole USD, optional u8 venue defaulting to 1 |
| 2 | Anyone may settle previously confirmed debt | 7 | None |

All instructions use these accounts in order. Account numbers start at zero.

| Index | Account | Access |
|---:|---|---|
| 0 | New or existing 120-byte program-owned policy state | Writable. Must also sign initialization |
| 1 | Keeper bound during initialization | Signer on initialization and observation. Read-only for settlement |
| 2 | Classic SPL or supported Token-2022 mint | Writable |
| 3 | Explicit token vault for that mint | Writable |
| 4 | PDA derived under this program from ASCII burn and raw state public key | Read-only |
| 5 | Token program owning both mint and vault | Read-only |
| 6 | Solana Clock sysvar | Read-only |
| 7–11 | Pump curve, PumpSwap pool, base vault, quote vault, Pyth SOL/USD | Read-only. Only for on-chain observations |

Initialization requires an immutable six-decimal supply no larger than one billion tokens and no freeze authority. Mint authority must already be revoked. Holder burns never reduce the nominal schedule. The vault must be initialized and non-native, have the PDA as owner, and have neither a delegate nor a close authority. Supported layouts are classic SPL, plain Token-2022, or Token-2022 with a self-referencing metadata pointer and optional embedded metadata. The vault can carry ImmutableOwner. Unsupported extensions fail closed.

## State

| Offset | Field |
|---:|---|
| 0–1 | Magic byte 71, then PDA bump |
| 2–4 | Paid tier count, latest observed tier count, highest confirmed tier count |
| 5–7 | Active flag, venue (0 none, 1 curve, 2 swap), build version |
| 8–15 | Last accepted observation slot, little-endian u64 |
| 16–47 | Keeper public key |
| 48–79 | Mint public key |
| 80–111 | Vault public key |
| 112–119 | Last accepted execution slot, little-endian u64 |

A pair must be 16–150 slots apart on the same venue. Early submissions fail. A longer gap restarts confirmation. The lower tier of each pair can raise the persistent confirmed high. Moving from curve to swap starts a fresh pair and preserves the high. A return to the curve fails. Synthetic observations also enforce freshness within 32 slots and monotonically increasing observation times.

An unfunded state can record new highs. On initialization, observation or settlement, a vault holding at least 500 million tokens activates permanently. Anyone can pay for settlement using the stored keeper address, without the keeper signature. Settlement uses no pricing accounts, cannot raise the high and cannot advance the confirmation clock. It catches up to the highest confirmed tier in a single BurnChecked instruction. Later burns require enough balance to cover the entire unpaid schedule. All rates in schedule.csv use the original one billion as their denominator. Extra deposits remain in the vault indefinitely. There is no sweep, early release, key rotation or withdrawal instruction. Losing the keeper key prevents future observations. An upgrade authority can still replace upgradeable code.

## Policy errors

| Code | Reason |
|---:|---|
| 1–5 | Account count, state owner or size, keeper signature, token program or Clock |
| 6–10 | Mint or vault layout, authority, ownership, writability or initialization |
| 11–13 | PDA derivation, initialization or supply bounds |
| 14–16 | Invalid instruction, incompatible state or account mismatch |
| 17–18 | Observation freshness, ordering or minimum spacing |
| 19–20 | Inadequate remaining reserve, invalid venue or reverse migration |

The live pricing module and SPL Token CPI can return additional errors. A failed transaction reverts the policy update and any burn together.

## Pricing errors

| Code | Reason |
|---:|---|
| 30–31 | Nested call or a writable price input |
| 32–34 | Oracle address, receiver, feed, verification, exponent, price, age or confidence |
| 35–38 | Curve address, layout, quote, mode, migration or reserve bounds |
| 40–44 | Pool owner, length, discriminator, authority, pair, index, bump or token addresses |
| 45–48 | Token account checks, insufficient fee-adjusted liquidity, invalid signed adjustment or empty quote |

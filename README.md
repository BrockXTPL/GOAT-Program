# The Burning Goat

A Solana burn vault, Windows launcher and read-only dashboard for a SOL-paired Pump launch. This is a source distribution. It starts disarmed and contains no deployment, wallet, runtime configuration or transaction history.

## How it works

The launcher watches a configured creator for a new, signed Pump `create_v2` transaction after the arming checkpoint. It verifies the exact mint and metadata for The Burning Goat (GOAT). A manual mint entry can resume an existing policy. The keeper submits observations from the Pump curve and later from the canonical PumpSwap pool.

The program records the lower qualifying tier of two observations on the same venue, 16–150 slots apart. It can record a high before funding. Settlement requires the full 500 million token reserve and a successful transaction. Two qualifying observations at $100,000 establish a cumulative target of 60 million tokens. See [the schedule](schedule.csv) and [the program interface](ABI.md).

| Component | Location |
| --- | --- |
| Solana program and account pricing | [goat.c](goat.c), [pricing.h](pricing.h) |
| Transaction handling and wallet watch | [engine.py](engine.py), [keeper.py](keeper.py), [watch.py](watch.py) |
| Windows desktop app | [desktop.py](desktop.py), [launcher.py](launcher.py) |
| Read-only dashboard | [dashboard](dashboard/) |

## Build and test

Use Windows x64, Python 3.12 with Tk and the LLVM tools from [Anza platform-tools v1.59](https://github.com/anza-xyz/platform-tools/releases/tag/v1.59). Extract the tools alongside the repository or adjust the path below. From the project root in PowerShell, run the following.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python build.py --bin ..\platform-tools\llvm\bin
python build.py --bin ..\platform-tools\llvm\bin --test-only
python -B -m unittest discover -v
python -B desktop.py --rehearse
python -B desktop.py
```

Both builds are required for local rehearsal. Never deploy `goat-test-only.so` for real assets. The account-priced build is checked against the SHA-256 digest in the keeper. The simulation uses disposable keys and synthetic history. It does not establish that a mainnet deployment is safe.

To package the desktop app after building both programs, install `pyinstaller==6.21.0` in the same virtual environment and run `.\package.ps1`. The executable is created in `dist`.

## Configuration and privacy

- An unset `GOAT_CREATOR` blocks live preflight. Set it to a public creator address in the launcher environment and the dashboard server environment. Only public addresses belong in these fields. `GOAT_TEST_PAYER` can identify a test account to exclude.
- Set `GOAT_RPC` and `GOAT_BACKUP_RPC` outside the repository. Use dedicated providers with finalized history. The fee wallet must be separate from the creator wallet. Keep it outside the repository. The app uses its own local Source-Profile directory.
- Optional Vercel publishing requires a signed-in CLI, both project and team IDs, and a stable production alias. The launcher substitutes the verified public creator into the temporary frontend during publication. A live dashboard intentionally displays public policy addresses. Never commit a generated policy or deployment directory.
- The application must remain online to observe prices. Missed highs cannot be recovered from historical charts. Deposits have no refund or sweep instruction. Verify program bytes, immutability, mint, vault and remaining reserve independently before funding.

The vendored SDK subset includes its [license](sdk/LICENSE). Font licenses are in [dashboard/public](dashboard/public/).


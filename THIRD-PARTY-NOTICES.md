# Third-Party Notices

This project is licensed under the MIT License (see `LICENSE`).

Portions of the backend BLE implementation, session strategy, and Xiaomi Cloud QR-login flow were adapted from the following MIT-licensed open-source projects. The original copyright and license notices are preserved below.

## li-hardy-han/cuktech-10-ultra-control

Source: https://github.com/li-hardy-han/cuktech-10-ultra-control
License: MIT

Adapted files:
- `backend/ble/controller.py`
- `backend/ble/protocol.py`
- `backend/session.py` (from `app/session.py`)
- `backend/login.py` (from `app/xlogin.py`)
- `backend/xcloud.py` (from `src/xcloud.py`)
- `backend/state.py`, `backend/state_protocol_v2.py`

## kairui1108/cuktech-ble-ha

Source: https://github.com/kairui1108/cuktech-ble-ha
License: MIT

Upstream protocol research and reference implementation for the CUKTECH 10 GaN Charger Ultra (also the origin of the controller code above).

## PiotrMachowski/Xiaomi-cloud-tokens-extractor

Source: https://github.com/PiotrMachowski/Xiaomi-cloud-tokens-extractor
License: MIT

Xiaomi Cloud device-code login / token extraction approach used by `backend/xcloud.py`.

---

Both upstream projects are provided "as is", without warranty of any kind. This project is an unofficial community work and is not affiliated with or endorsed by CUKTECH or Xiaomi.

# Polymarket Copy Trader

A paper-trading bot that copies trades from a target Polymarket account in real time, with a Streamlit dashboard for monitoring performance, P&L, and trade comparisons.

## Run locally

```bash
pip install -r requirements.txt
streamlit run dashboard.py
```

## Configure credentials

Create `.streamlit/secrets.toml` in the project directory:

```toml
[auth]
username = "your_username"
password_hash = "sha256_hex_digest_of_your_password"
```

Generate a password hash:

```python
import hashlib
hashlib.sha256("your_password".encode()).hexdigest()
```

If no secrets file is present, the dashboard falls back to built-in demo credentials.

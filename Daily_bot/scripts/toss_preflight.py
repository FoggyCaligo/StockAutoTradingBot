"""Read-only Toss connectivity preflight. No order submission or cancellation."""
from pathlib import Path
from dotenv import load_dotenv
from Daily_bot.broker.toss_client import TossClient

def main():
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    client = TossClient(is_real_trade=False)
    if not client.client_id or not client.client_secret or not client.account_seq.isdigit():
        raise SystemExit("TOSS_CLIENT_ID, TOSS_CLIENT_SECRET and TOSS_ACCOUNT_SEQ are required")
    client.auth()
    if not any(str(x["accountSeq"]) == client.account_seq and x["accountType"] == "BROKERAGE"
               for x in client.get_accounts()):
        raise SystemExit("Selected Toss brokerage account not found")
    client.get_orderable_cash()
    positions = client.get_positions()
    orders = client.get_open_orders()
    snapshot = client.get_20hoga("005930")
    if not snapshot.bids or not snapshot.asks or snapshot.current_price <= 0:
        raise SystemExit("No valid two-sided domestic orderbook; retry during regular trading")
    print("Toss auth, account, cash, positions, orders and quote queries OK")
    print(f"Domestic holdings={len(positions)}, open orders={len(orders)}")
    if positions or orders:
        raise SystemExit("Account is not empty. Do not switch until holdings/orders have been reviewed.")

if __name__ == "__main__":
    main()

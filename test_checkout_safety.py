import argparse
import threading
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed

import httpx


def login(client: httpx.Client, email: str, password: str) -> str:
    response = client.post(
        "/auth/login",
        data={"username": email, "password": password},
    )
    response.raise_for_status()
    return response.json()["access_token"]


def admin_token(client: httpx.Client, email: str, password: str) -> str:
    return login(client, email, password)


def set_stock(
    client: httpx.Client,
    admin_token: str,
    product_id: int,
    stock: int,
) -> dict:
    response = client.patch(
        f"/products/{product_id}",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"stock": stock},
    )
    response.raise_for_status()
    return response.json()


def create_accounts(
    client: httpx.Client,
    password: str,
    count: int,
    product_id: int,
) -> list[tuple[str, str]]:
    run_id = uuid.uuid4().hex[:8]
    accounts = []

    for i in range(count):
        email = f"safety-{run_id}-{i}@example.com"
        response = client.post(
            "/auth/register",
            json={"email": email, "password": password},
        )

        if response.status_code not in (201, 409):
            raise RuntimeError(
                f"Registration failed for {email}: "
                f"{response.status_code} {response.text}"
            )

        token = login(client, email, password)
        cart = client.post(
            "/cart/items",
            headers={"Authorization": f"Bearer {token}"},
            json={"product_id": product_id, "quantity": 1},
        )
        cart.raise_for_status()
        accounts.append((email, token))

    return accounts


def run_burst(
    base_url: str,
    tokens: list[str],
    idem_key: str,
) -> list[tuple[int, str]]:
    barrier = threading.Barrier(len(tokens))
    start = threading.Event()

    def worker(token: str):
        barrier.wait(timeout=10)
        start.wait()
        with httpx.Client(base_url=base_url, timeout=30.0) as client:
            response = client.post(
                "/checkout",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Idempotency-Key": idem_key,
                },
            )
            return response.status_code, response.text

    with ThreadPoolExecutor(max_workers=len(tokens)) as pool:
        futures = [pool.submit(worker, token) for token in tokens]
        start.set()
        return [future.result() for future in as_completed(futures)]


def count_orders(base_url: str, tokens: list[str]) -> int:
    total = 0
    for token in tokens:
        with httpx.Client(base_url=base_url, timeout=30.0) as client:
            response = client.get(
                "/orders",
                headers={"Authorization": f"Bearer {token}"},
            )
            response.raise_for_status()
            total += len(response.json())
    return total


def print_results(name: str, results: list[tuple[int, str]], orders: int):
    counts = Counter(status for status, _ in results)
    print(f"\n{name}")
    print("HTTP status counts:", dict(sorted(counts.items())))
    print("Orders returned by /orders:", orders)


def same_user_test(
    base_url: str,
    password: str,
    product_id: int,
) -> tuple[list[tuple[int, str]], int]:
    with httpx.Client(base_url=base_url, timeout=30.0) as client:
        accounts = create_accounts(client, password, 1, product_id)

    token = accounts[0][1]
    idem_key = f"same-{uuid.uuid4().hex}"
    results = run_burst(base_url, [token] * 20, idem_key)
    orders = count_orders(base_url, [token])

    return results, orders


def different_users_test(
    base_url: str,
    password: str,
    product_id: int,
) -> tuple[list[tuple[int, str]], int]:
    with httpx.Client(base_url=base_url, timeout=30.0) as client:
        accounts = create_accounts(client, password, 20, product_id)

    tokens = [token for _, token in accounts]
    idem_key = f"different-{uuid.uuid4().hex}"
    results = run_burst(base_url, tokens, idem_key)
    orders = count_orders(base_url, tokens)

    return results, orders


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--password", default="LoadTest123!")
    parser.add_argument("--product-id", type=int, required=True)
    parser.add_argument("--initial-stock", type=int, required=True)
    parser.add_argument("--admin-email", default="admin@shop.com")
    parser.add_argument("--admin-password", default="password123")
    parser.add_argument(
        "--scenario",
        choices=["same", "different", "both"],
        default="both",
    )
    args = parser.parse_args()

    if args.initial_stock < 0:
        parser.error("--initial-stock must be >= 0")

    with httpx.Client(base_url=args.base_url, timeout=30.0) as client:
        health = client.get("/health")
        health.raise_for_status()
        token = admin_token(
            client,
            args.admin_email,
            args.admin_password,
        )

        if args.scenario in ("same", "both"):
            set_stock(client, token, args.product_id, args.initial_stock)
            same_results, same_orders = same_user_test(
                args.base_url,
                args.password,
                args.product_id,
            )
            print_results("Same user / same key", same_results, same_orders)

            product = client.get(f"/products/{args.product_id}")
            product.raise_for_status()
            print("Stock after same-user test:", product.json()["stock"])

        if args.scenario in ("different", "both"):
            set_stock(client, token, args.product_id, args.initial_stock)
            different_results, different_orders = different_users_test(
                args.base_url,
                args.password,
                args.product_id,
            )
            print_results(
                "Different users / shared key",
                different_results,
                different_orders,
            )

            product = client.get(f"/products/{args.product_id}")
            product.raise_for_status()
            print("Stock after different-users test:", product.json()["stock"])

    expected = min(args.initial_stock, 20)
    print("\nExpected for different users with locks:", expected)
    print("Expected for same user with same key:", 1 if args.initial_stock >= 1 else 0)


if __name__ == "__main__":
    main()
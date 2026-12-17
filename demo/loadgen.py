"""Steady traffic against the gateway: python loadgen.py http://localhost:8000 --rps 20"""
import argparse
import asyncio
import random

import httpx


async def main(url: str, rps: float):
    async with httpx.AsyncClient(timeout=5) as c:
        while True:
            path = random.choices(["/api/checkout", "/api/products", "/api/orders/1"], [2, 6, 2])[0]
            asyncio.create_task(c.post(url + path))
            await asyncio.sleep(random.expovariate(rps))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("url", nargs="?", default="http://gateway:8000")
    p.add_argument("--rps", type=float, default=20)
    a = p.parse_args()
    asyncio.run(main(a.url, a.rps))

#!/usr/bin/env python3
"""Estimativa de custo de tokens usando preços fornecidos pelo operador.

O Tamakoshi NÃO embute preço de provedor: este script apenas aplica a fórmula
`tokens_in/1e6 * preco_in + tokens_out/1e6 * preco_out` aos números que você
passar. A saída é explicitamente uma estimativa, não uma fatura oficial.
"""
from __future__ import annotations

import argparse
import json
import sys


def estimate(tokens_in: int, tokens_out: int, price_in: float,
             price_out: float, currency: str = "BRL") -> dict:
    if tokens_in < 0 or tokens_out < 0:
        raise ValueError("tokens devem ser >= 0")
    if price_in < 0 or price_out < 0:
        raise ValueError("preços unitários devem ser >= 0")
    cost_in = tokens_in / 1_000_000 * price_in
    cost_out = tokens_out / 1_000_000 * price_out
    return {
        "estimate": True,
        "note": "Estimativa com preços fornecidos pelo operador; não é preço oficial do provedor.",
        "currency": currency,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "price_in_per_million": price_in,
        "price_out_per_million": price_out,
        "cost_in": round(cost_in, 6),
        "cost_out": round(cost_out, 6),
        "total": round(cost_in + cost_out, 6),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Estimativa de custo por tokens (preços do operador)")
    parser.add_argument("--tokens-in", type=int, required=True)
    parser.add_argument("--tokens-out", type=int, required=True)
    parser.add_argument("--price-in", type=float, required=True,
                        help="preço por 1 milhão de tokens de entrada, na moeda informada")
    parser.add_argument("--price-out", type=float, required=True,
                        help="preço por 1 milhão de tokens de saída, na moeda informada")
    parser.add_argument("--currency", default="BRL")
    args = parser.parse_args(argv)
    try:
        result = estimate(args.tokens_in, args.tokens_out, args.price_in,
                          args.price_out, args.currency)
    except ValueError as exc:
        print(f"erro: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Pure Black-Scholes Greeks implementation (no external options library)."""
from __future__ import annotations

import math
from dataclasses import dataclass

from scipy.stats import norm


@dataclass
class Greeks:
    delta: float
    gamma: float
    theta: float
    vega: float
    rho: float
    iv: float
    theo_price: float


def bs_put(S: float, K: float, T: float, r: float, sigma: float) -> Greeks:
    """Compute Black-Scholes Greeks for a European put.

    Args:
        S: Spot price
        K: Strike price
        T: Time to expiry in years
        r: Risk-free rate
        sigma: Implied volatility (annualised)

    Returns:
        Greeks dataclass with delta, gamma, theta, vega, rho, iv, theo_price.
    """
    if T <= 0:
        # At expiry
        intrinsic = max(K - S, 0.0)
        delta = -1.0 if S < K else 0.0
        return Greeks(delta=delta, gamma=0.0, theta=0.0, vega=0.0, rho=0.0, iv=sigma, theo_price=intrinsic)

    if sigma <= 0:
        sigma = 1e-8

    d1 = (math.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)

    N_d1 = norm.cdf(d1)
    N_d2 = norm.cdf(d2)
    n_d1 = norm.pdf(d1)

    # Put price
    theo_price = K * math.exp(-r * T) * norm.cdf(-d2) - S * norm.cdf(-d1)

    # Put delta (negative)
    delta = N_d1 - 1.0  # = -N(-d1)

    # Gamma (same for put and call)
    gamma = n_d1 / (S * sigma * math.sqrt(T))

    # Theta (per calendar day)
    theta = (
        -(S * n_d1 * sigma) / (2 * math.sqrt(T))
        + r * K * math.exp(-r * T) * norm.cdf(-d2)
    ) / 365.0
    theta = -theta  # convention: theta is the daily decay (negative for long, positive returned as-is)
    # Actually return raw theta as negative number (time decay hurts buyer)
    theta_raw = (
        -(S * n_d1 * sigma) / (2 * math.sqrt(T))
        + r * K * math.exp(-r * T) * norm.cdf(-d2)
    )
    theta = theta_raw / 365.0

    # Vega (per 1% move in vol, expressed per 1% = /100)
    vega = S * n_d1 * math.sqrt(T) / 100.0

    # Rho for put
    rho = -K * T * math.exp(-r * T) * norm.cdf(-d2) / 100.0

    return Greeks(
        delta=delta,
        gamma=gamma,
        theta=theta,
        vega=vega,
        rho=rho,
        iv=sigma,
        theo_price=theo_price,
    )


def bs_call(S: float, K: float, T: float, r: float, sigma: float) -> Greeks:
    """Compute Black-Scholes Greeks for a European call."""
    if T <= 0:
        intrinsic = max(S - K, 0.0)
        delta = 1.0 if S > K else 0.0
        return Greeks(delta=delta, gamma=0.0, theta=0.0, vega=0.0, rho=0.0, iv=sigma, theo_price=intrinsic)

    if sigma <= 0:
        sigma = 1e-8

    d1 = (math.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)

    N_d1 = norm.cdf(d1)
    N_d2 = norm.cdf(d2)
    n_d1 = norm.pdf(d1)

    theo_price = S * N_d1 - K * math.exp(-r * T) * N_d2

    delta = N_d1
    gamma = n_d1 / (S * sigma * math.sqrt(T))
    theta_raw = (
        -(S * n_d1 * sigma) / (2 * math.sqrt(T))
        - r * K * math.exp(-r * T) * N_d2
    )
    theta = theta_raw / 365.0
    vega = S * n_d1 * math.sqrt(T) / 100.0
    rho = K * T * math.exp(-r * T) * N_d2 / 100.0

    return Greeks(
        delta=delta,
        gamma=gamma,
        theta=theta,
        vega=vega,
        rho=rho,
        iv=sigma,
        theo_price=theo_price,
    )


def find_strike_by_delta(
    S: float,
    T: float,
    r: float,
    sigma: float,
    target_delta: float,
) -> float:
    """Binary search for put strike that achieves abs(delta) ≈ target_delta.

    Args:
        S: Spot price
        T: Time to expiry in years
        r: Risk-free rate
        sigma: Implied volatility
        target_delta: Target |delta| (positive, e.g. 0.25)

    Returns:
        Strike price K such that |bs_put(S,K,T,r,sigma).delta| ≈ target_delta
    """
    target_delta = abs(target_delta)
    lo, hi = S * 0.30, S * 0.99

    for _ in range(60):
        mid = (lo + hi) / 2.0
        g = bs_put(S, mid, T, r, sigma)
        current_abs_delta = abs(g.delta)
        if abs(current_abs_delta - target_delta) < 1e-5:
            break
        # Higher strike → higher abs(delta) for put
        if current_abs_delta < target_delta:
            lo = mid
        else:
            hi = mid

    return (lo + hi) / 2.0


def annualized_return(premium: float, strike: float, dte: int) -> float:
    """Annualised return on collateral for a short put.

    Args:
        premium: Option premium per share
        strike: Strike price (= collateral per share)
        dte: Days to expiration

    Returns:
        Annualised return as decimal (e.g. 0.18 = 18%)
    """
    if strike <= 0 or dte <= 0:
        return 0.0
    return (premium / strike) * (365.0 / dte)


def expected_value_csp(
    S: float,
    K: float,
    T: float,
    r: float,
    sigma: float,
    premium: float,
) -> float:
    """Expected value of a cash-secured put.

    EV = premium × P(OTM) − (K × 0.10) × P(ITM)

    Args:
        S: Spot price
        K: Strike price
        T: Time to expiry in years
        r: Risk-free rate
        sigma: Implied volatility
        premium: Premium received per share

    Returns:
        Expected value per share
    """
    if T <= 0 or sigma <= 0:
        return premium if S >= K else -K * 0.10

    d2 = (math.log(S / K) + (r - 0.5 * sigma ** 2) * T) / (sigma * math.sqrt(T))

    p_otm = norm.cdf(d2)   # prob(S_T > K) = prob put expires OTM
    p_itm = 1.0 - p_otm

    ev = premium * p_otm - (K * 0.10) * p_itm
    return ev

from nse_engine.settlement import settle_option_at_expiry


def test_european_expiry_settlement_uses_underlying_index_not_option_candle():
    # ITM CE: Spot settle 24250, Strike 24000 -> intrinsic = 250
    res = settle_option_at_expiry(
        symbol="NIFTY",
        expiry_date="2026-06-30",
        strike=24000,
        option_type="CE",
        side="BUY",
        entry_px=150.0,
        qty=65,
        underlying_settle_override=24250.0,
    )
    assert res["ok"] is True
    assert res["record_type"] == "EXPIRY_SETTLEMENT"
    assert res["status"] == "SETTLED_ITM_EXERCISED"
    assert res["underlying_settle_px"] == 24250.0
    assert res["intrinsic_value"] == 250.0
    assert res["gross_pnl"] == (250.0 - 150.0) * 65
    assert res["costs"] > 0


def test_otm_expiry_settlement_expires_worthless():
    res = settle_option_at_expiry(
        symbol="NIFTY",
        expiry_date="2026-06-30",
        strike=24500,
        option_type="CE",
        side="SELL",
        entry_px=80.0,
        qty=65,
        underlying_settle_override=24250.0,
    )
    assert res["ok"] is True
    assert res["status"] == "EXPIRED_OTM_WORTHLESS"
    assert res["intrinsic_value"] == 0.0
    assert res["exercised"] is False
    assert res["gross_pnl"] == 80.0 * 65


def test_seller_itm_settlement_pays_zero_exercise_stt():
    res = settle_option_at_expiry(
        symbol="NIFTY",
        expiry_date="2026-06-30",
        strike=24000,
        option_type="CE",
        side="SELL",
        entry_px=150.0,
        qty=65,
        underlying_settle_override=24250.0,
    )
    assert res["ok"] is True
    assert res["exercised"] is True
    # Seller pays normal sell-side STT on entry premium (150*65*0.15%=14.62), NOT exercise STT on intrinsic (250*65*0.15%=24.38)
    assert res["cost_breakdown"]["stt"] == round(150.0 * 65 * 0.0015, 2)


def test_missing_underlying_settlement_fails_explicitly(tmp_path):
    res = settle_option_at_expiry(
        symbol="NIFTY",
        expiry_date="2099-01-01",
        strike=24000,
        option_type="PE",
        side="BUY",
        entry_px=100.0,
        qty=65,
        fno_dir=str(tmp_path),
    )
    assert res["ok"] is False
    assert res["status"] == "SETTLEMENT_VALUE_UNAVAILABLE"

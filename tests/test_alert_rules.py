from features import alert_rules


def test_normalize_class_name():
    assert alert_rules.normalize_class_name("NO-Safety Vest") == "nosafetyvest"
    assert alert_rules.normalize_class_name(" no_hardhat ") == "nohardhat"
    assert alert_rules.normalize_class_name(None) == ""


def test_is_no_hardhat_and_vest():
    assert alert_rules.is_no_hardhat("NO-Hardhat")
    assert alert_rules.is_no_hardhat("nohelmet")
    assert not alert_rules.is_no_hardhat("Hardhat")
    assert alert_rules.is_no_vest("NO-Safety Vest")
    assert alert_rules.is_no_vest("novest")
    assert not alert_rules.is_no_vest("Safety Vest")


def test_alert_type_for():
    assert alert_rules.alert_type_for("ppe", "NO-Hardhat", "PPE_VIOLATION") == "PPE_NO_HARDHAT"
    assert alert_rules.alert_type_for("ppe", "NO-Safety Vest", "PPE_VIOLATION") is None
    assert alert_rules.alert_type_for("ppe", "Person", "OUT_ZONE") is None
    assert alert_rules.alert_type_for("ppe", "Person", "IN_ZONE") is None
    assert alert_rules.alert_type_for("fire_smoke", "Fire", "ALERT") == "FIRE_SMOKE"
    assert alert_rules.alert_type_for("fire_smoke", "Fire", "PENDING") is None


def test_alert_type_for_detection():
    assert alert_rules.alert_type_for_detection(
        {"status": "PENDING", "class": "Fire", "model": "fire_smoke"}) is None
    assert alert_rules.alert_type_for_detection(
        {"status": "PPE_VIOLATION", "class": "NO-Hardhat", "model": "ppe"}) == "PPE_NO_HARDHAT"
    assert alert_rules.alert_type_for_detection(
        {"status": "PPE_VIOLATION", "class": "NO-Safety Vest", "model": "ppe"}) is None
    assert alert_rules.alert_type_for_detection(
        {"status": "OUT_ZONE", "class": "Person", "model": "ppe"}) is None
    assert alert_rules.alert_type_for_detection(
        {"status": "ALERT", "class": "Smoke", "model": "fire_smoke"}) == "FIRE_SMOKE"
    assert alert_rules.alert_type_for_detection(
        {"status": "", "class": "Person", "alert_type": "PPE_NO_HARDHAT"}) == "PPE_NO_HARDHAT"
    assert alert_rules.alert_type_for_detection(
        {"status": "", "class": "Person", "type": "ZONE_OUT"}) == "ZONE_OUT"
    assert alert_rules.alert_type_for_detection({"status": "", "class": "Person"}) is None
    assert alert_rules.alert_type_for_detection(None) is None

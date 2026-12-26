import compat


def test_trusted_torch_load_is_scoped():
    original = compat.torch.load
    calls = {}

    def fake_load(*args, **kwargs):
        calls.update(kwargs)
        return "loaded"

    compat.torch.load = fake_load
    try:
        with compat.trusted_torch_load():
            assert compat.torch.load("weights.pt") == "loaded"
        assert compat.torch.load is fake_load
    finally:
        compat.torch.load = original
    assert calls["weights_only"] is False

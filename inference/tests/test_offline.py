import huggingface_hub.constants

import inference_server


def test_package_switches_hugging_face_offline() -> None:
    assert inference_server.__name__ == "inference_server"
    assert huggingface_hub.constants.HF_HUB_OFFLINE is True
    assert huggingface_hub.constants.HF_HUB_DISABLE_TELEMETRY is True

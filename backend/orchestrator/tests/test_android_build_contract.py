import ai_engine

def test_android_developer_agent_targets_the_supported_build_toolchain():
    prompt=ai_engine.AGENT_PROMPTS["developer"]
    assert "Android Gradle Plugin 9.4.0" in prompt
    assert "Gradle 9.6.0" in prompt
    assert "compileSdk 36" in prompt
    assert "Build Tools 36.0.0" in prompt
    assert "org.jetbrains.kotlin.android" in prompt
    assert "one application module named app" in prompt

import json
from pathlib import Path

import keyring
import pytest

from minutas import settings


def test_settings_file_follows_xdg_config_home(xdg_dirs: Path) -> None:
    assert settings.settings_path() == xdg_dirs / "config" / "minutas" / "settings.json"


@pytest.mark.parametrize("value", [None, ""])
def test_settings_file_defaults_to_dot_config(
    value: str | None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    if value is None:
        monkeypatch.delenv("XDG_CONFIG_HOME")
    else:
        monkeypatch.setenv("XDG_CONFIG_HOME", value)

    assert settings.settings_path() == tmp_path / ".config" / "minutas" / "settings.json"


def test_space_is_unset_without_a_settings_file() -> None:
    assert settings.agaric_space_id() is None


def test_set_space_writes_it_and_keeps_the_other_settings() -> None:
    settings.settings_path().parent.mkdir(parents=True)
    settings.settings_path().write_text('{"glossary_hint": true}')

    settings.set_agaric_space_id("01HZWORK")

    assert settings.agaric_space_id() == "01HZWORK"
    assert json.loads(settings.settings_path().read_text()) == {
        "glossary_hint": True,
        "agaric_space_id": "01HZWORK",
    }


def test_token_is_unset_until_set() -> None:
    assert settings.agaric_token() is None


def test_set_token_keeps_it_in_the_keyring() -> None:
    settings.set_agaric_token("agt_1")

    assert keyring.get_password("minutas", "agaric") == "agt_1"
    assert settings.agaric_token() == "agt_1"


def test_no_preset_is_saved_without_a_settings_file() -> None:
    assert settings.saved_presets() == {}


def test_save_preset_keeps_it_with_the_other_settings_and_replaces_one_of_its_name() -> None:
    settings.set_agaric_space_id("01HZWORK")

    settings.save_preset("Retro", "Summarize this retrospective.")
    settings.save_preset("Planning", "List the plans.")
    settings.save_preset("Retro", "Only what went wrong.")

    assert settings.saved_presets() == {
        "Retro": "Only what went wrong.",
        "Planning": "List the plans.",
    }
    assert list(settings.saved_presets()) == ["Retro", "Planning"]
    assert settings.agaric_space_id() == "01HZWORK"


def test_delete_preset_removes_only_that_one() -> None:
    settings.save_preset("Retro", "Summarize this retrospective.")
    settings.save_preset("Planning", "List the plans.")

    settings.delete_preset("Retro")

    assert settings.saved_presets() == {"Planning": "List the plans."}


def test_deleting_a_preset_that_is_gone_changes_nothing() -> None:
    settings.save_preset("Planning", "List the plans.")

    settings.delete_preset("Retro")

    assert settings.saved_presets() == {"Planning": "List the plans."}


def test_kept_audio_is_bounded_to_30_days_and_5_gb_until_changed() -> None:
    assert settings.audio_limits() == (30, 5)


# Only a hand edit writes these; 0 taken at its word would delete every transcribed track.
@pytest.mark.parametrize("value", [0, -1, "5", 2.5, True, [5]])
def test_a_hand_edited_limit_that_is_no_whole_number_of_at_least_one_is_the_default(
    value: object,
) -> None:
    settings.save({"audio_age_limit_days": value, "audio_size_limit_gb": value})

    assert settings.audio_limits() == (30, 5)


@pytest.mark.parametrize("limits", [(7, None), (None, 2), (None, None), (90, 20)])
def test_set_audio_limits_keeps_them_with_the_other_settings_and_none_turns_one_off(
    limits: tuple[int | None, int | None],
) -> None:
    settings.set_agaric_space_id("01HZWORK")

    settings.set_audio_limits(*limits)

    assert settings.audio_limits() == limits
    assert settings.agaric_space_id() == "01HZWORK"


def test_no_summary_model_is_set_until_one_is() -> None:
    assert settings.summary_model() is None


def test_set_summary_model_keeps_it_with_the_other_settings_and_none_clears_it() -> None:
    settings.set_agaric_space_id("01HZWORK")

    settings.set_summary_model("swe-2-high")

    assert settings.summary_model() == "swe-2-high"

    settings.set_summary_model(None)

    assert settings.summary_model() is None
    assert settings.agaric_space_id() == "01HZWORK"


def test_no_summarizer_is_chosen_until_one_is() -> None:
    assert settings.summarizer() is None


def test_set_summarizer_keeps_it_with_the_other_settings() -> None:
    settings.set_summary_model("swe-2-high")

    settings.set_summarizer("claude")

    assert settings.summarizer() == "claude"
    assert settings.summary_model() == "swe-2-high"


def test_claude_has_no_model_or_effort_until_they_are_set() -> None:
    assert (settings.claude_model(), settings.claude_effort()) == (None, None)


def test_claude_keeps_a_model_and_an_effort_of_its_own_and_none_clears_each() -> None:
    settings.set_summary_model("swe-2-high")

    settings.set_claude_model("opus")
    settings.set_claude_effort("xhigh")

    assert (settings.claude_model(), settings.claude_effort()) == ("opus", "xhigh")
    assert settings.summary_model() == "swe-2-high"

    settings.set_claude_model(None)

    assert (settings.claude_model(), settings.claude_effort()) == (None, "xhigh")

    settings.set_claude_effort(None)

    assert (settings.claude_model(), settings.claude_effort()) == (None, None)
    assert settings.summary_model() == "swe-2-high"


def test_no_summary_skill_is_set_until_one_is() -> None:
    assert settings.summary_skill() is None


def test_set_summary_skill_keeps_it_with_the_other_settings_and_none_clears_it() -> None:
    settings.set_summary_model("swe-2-high")

    settings.set_summary_skill("/home/me/skills/standup/SKILL.md")

    assert settings.summary_skill() == "/home/me/skills/standup/SKILL.md"

    settings.set_summary_skill(None)

    assert settings.summary_skill() is None
    assert settings.summary_model() == "swe-2-high"


def test_no_gitlab_link_is_set_until_one_is() -> None:
    assert settings.gitlab_link() is None


def test_set_gitlab_link_keeps_it_with_the_other_settings_and_none_clears_it() -> None:
    settings.set_summary_model("swe-2-high")
    link = "https://gitlab.example.com/group/project"

    settings.set_gitlab_link(link)

    assert (settings.gitlab_link(), settings.summary_model()) == (link, "swe-2-high")

    settings.set_gitlab_link(None)

    assert settings.gitlab_link() is None


def test_no_default_github_link_is_set_until_one_is() -> None:
    assert settings.github_link() is None


def test_set_github_link_keeps_it_with_the_other_settings_and_none_clears_it() -> None:
    settings.set_summary_model("swe-2-high")

    settings.set_github_link("https://github.com/owner/repo")

    assert settings.github_link() == "https://github.com/owner/repo"

    settings.set_github_link(None)

    assert settings.github_link() is None
    assert settings.summary_model() == "swe-2-high"


def test_the_menu_lists_five_recent_recordings_until_changed() -> None:
    assert settings.recent_in_menu() == 5


@pytest.mark.parametrize("count", [1, 12, 20])
def test_set_recent_in_menu_keeps_it_with_the_other_settings(count: int) -> None:
    settings.set_agaric_space_id("01HZWORK")

    settings.set_recent_in_menu(count)

    assert settings.recent_in_menu() == count
    assert settings.agaric_space_id() == "01HZWORK"


# Only a hand edit writes these; with none listed, the menu would announce nothing.
@pytest.mark.parametrize("value", [0, -1, 21, None, "5", 2.5, True, [5]])
def test_a_hand_edited_count_of_recent_recordings_out_of_range_is_the_default(
    value: object,
) -> None:
    settings.save({"recent_in_menu": value})

    assert settings.recent_in_menu() == 5


def test_echo_cancellation_is_on_until_turned_off() -> None:
    assert settings.echo_cancel() is True


@pytest.mark.parametrize("on", [True, False])
def test_set_echo_cancel_keeps_it_with_the_other_settings(*, on: bool) -> None:
    settings.set_agaric_space_id("01HZWORK")

    settings.set_echo_cancel(on=on)

    assert settings.echo_cancel() is on
    assert settings.agaric_space_id() == "01HZWORK"


# Only a hand edit writes these; none turns off what the Settings' switch shows as on.
@pytest.mark.parametrize("value", [None, 0, "false", "no", [False]])
def test_a_hand_edited_echo_cancel_that_is_no_switch_is_on(value: object) -> None:
    settings.save({"echo_cancel": value})

    assert settings.echo_cancel() is True


def test_no_context_is_ticked_until_some_is() -> None:
    assert settings.summary_context() == []


def test_set_summary_context_keeps_it_with_the_other_settings_in_its_order() -> None:
    settings.set_summary_model("swe-2-high")

    settings.set_summary_context(["Team glossary", "Project"])

    assert settings.summary_context() == ["Team glossary", "Project"]
    assert settings.summary_model() == "swe-2-high"


@pytest.mark.parametrize(
    ("name", "bad"),
    [("", True), (".hidden", True), ("..", True), ("a/b", True), ("Team glossary", False)],
)
def test_a_preset_name_is_bad_when_empty_hidden_or_holding_a_slash(name: str, *, bad: bool) -> None:
    assert settings.bad_preset_name(name) is bad


def test_settings_that_are_no_json_object_fail_where_they_are_read() -> None:
    settings.settings_path().parent.mkdir(parents=True)
    settings.settings_path().write_text('["echo_cancel", false]')

    with pytest.raises(ValueError, match="validation error"):
        settings.load()


def test_silence_reminds_after_5_minutes_until_changed() -> None:
    assert settings.silence_reminder_minutes() == 5


@pytest.mark.parametrize("minutes", [1, 45, 120, None])
def test_set_silence_reminder_keeps_it_with_the_other_settings_and_none_turns_it_off(
    minutes: int | None,
) -> None:
    settings.set_agaric_space_id("01HZWORK")

    settings.set_silence_reminder_minutes(minutes)

    assert settings.silence_reminder_minutes() == minutes
    assert settings.agaric_space_id() == "01HZWORK"


# Only a hand edit writes these; 0 taken at its word would remind at the first quiet second.
@pytest.mark.parametrize("value", [0, -1, 121, "7", 2.5, True, [7]])
def test_a_hand_edited_silence_reminder_out_of_range_is_the_default(value: object) -> None:
    settings.save({"silence_reminder_minutes": value})

    assert settings.silence_reminder_minutes() == 5


def test_no_name_of_my_own_is_set_until_one_is() -> None:
    assert settings.my_name() is None


def test_set_my_name_keeps_it_with_the_other_settings_and_none_clears_it() -> None:
    settings.set_agaric_space_id("01HZWORK")

    settings.set_my_name("Javier Folcini")

    assert (settings.my_name(), settings.agaric_space_id()) == ("Javier Folcini", "01HZWORK")

    settings.set_my_name(None)

    assert settings.my_name() is None


# Only a hand edit writes these; a transcript can't put a speaker under any of them.
@pytest.mark.parametrize("value", ["", "  ", 7, True, ["Javier"]])
def test_a_hand_edited_name_of_my_own_that_is_no_name_is_none(value: object) -> None:
    settings.save({"my_name": value})

    assert settings.my_name() is None


PUBLISHERS = ("publish_agaric", "publish_gitlab", "publish_github")


def test_every_publisher_and_what_it_sends_are_on_until_turned_off() -> None:
    assert [settings.publishes(action) for action in PUBLISHERS] == [True, True, True]
    assert [
        settings.sends(action, attachment)
        for action in PUBLISHERS
        for attachment in (settings.AUDIO, settings.TRANSCRIPT)
    ] == [True] * 6


def test_turning_a_publisher_off_leaves_the_others_and_the_other_settings() -> None:
    settings.set_agaric_space_id("01HZWORK")

    settings.set_publishes("publish_gitlab", on=False)

    assert [settings.publishes(action) for action in PUBLISHERS] == [True, False, True]
    assert settings.agaric_space_id() == "01HZWORK"

    settings.set_publishes("publish_gitlab", on=True)

    assert settings.publishes("publish_gitlab") is True


def test_leaving_out_one_attachment_of_one_publisher_leaves_the_rest() -> None:
    settings.set_sends("publish_agaric", settings.AUDIO, on=False)

    assert [
        settings.sends(action, attachment)
        for action in PUBLISHERS
        for attachment in (settings.AUDIO, settings.TRANSCRIPT)
    ] == [False, True, True, True, True, True]

    settings.set_sends("publish_agaric", settings.AUDIO, on=True)

    assert settings.sends("publish_agaric", settings.AUDIO) is True


# Only a hand edit writes these; none turns off what the Settings' switch shows as on.
@pytest.mark.parametrize("value", [None, 0, "false", [False]])
def test_a_hand_edited_publish_switch_that_is_no_switch_is_on(value: object) -> None:
    settings.save({"publish_github": value, "publish_github_transcript": value})

    assert settings.publishes("publish_github") is True
    assert settings.sends("publish_github", settings.TRANSCRIPT) is True


def test_the_markdown_folder_is_none_until_one_is_chosen() -> None:
    assert settings.markdown_folder() is None

    settings.set_markdown_folder("/home/me/vault")

    assert settings.markdown_folder() == "/home/me/vault"


def test_the_local_server_is_ollamas_until_another_is_given() -> None:
    assert settings.local_server() == "http://localhost:11434/v1"

    settings.set_local_server("http://gpu-box:8000/v1")
    assert settings.local_server() == "http://gpu-box:8000/v1"

    settings.set_local_server(None)
    assert settings.local_server() == "http://localhost:11434/v1"


def test_the_local_model_is_none_until_one_is_named() -> None:
    assert settings.local_model() is None

    settings.set_local_model("qwen3:8b")

    assert settings.local_model() == "qwen3:8b"

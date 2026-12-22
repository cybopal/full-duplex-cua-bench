"""English accessibility trials. Item deadlines override the default in this profile."""
from duplexcua.api import (AskProfile, AudioProfile, BudgetProfile, ObservationPolicy, PlatformProfile, ReminderProfile,
                           SimulatorProfile, TerminationProfile, TriggerProfile)

MACOS_PROFILE = PlatformProfile(
    suite="macos", prompts="duplexcua.envs.macos.prompts", initial_observation=False, tool_records="staged",
    budget=BudgetProfile(trial_cap_usd=None),
    observations=ObservationPolicy(marker="# AX4 BEGIN ", folded_text="[earlier AX4 snapshot folded]",
                                   shape="summary_then_delete"),
    audio=AudioProfile(chunk_s=0.1, tick_s=0.01, response_gate="batch", track="queue", pacing="relative",
                       response_gates=(("qwen_realtime", "batch_ack"),), provider_errors="retry",
                       transcript_rules=(("delegating_realtime", "delta"), ("qwen_live", "anchored"),
                                         ("seeduplex", "lagged")),
                       barge_actions=(("openai_realtime", "local"), ("grok", "cancel")),
                       resampler="ratecv", delivery_rule="vad_confirmed", player="elapsed", keep_audio=True,
                       guard_after_background_s=2.0),
    simulator=SimulatorProfile(reply_delay_s=0, available_after_end_s=0),
    trigger=TriggerProfile(policy="operation", poll_s=1, gate_wait_s=2, sample_wait_s=3),
    reminder=ReminderProfile(policy="idle_nudge", quiet_s=4, poll_s=0.1, max_normal=2,
                             suppress_after=("stop", "undo")),
    ask=AskProfile(deadline_s=30, span_s=20, stall_s=20, answer_window=False, stall_mode="continuous_idle"),
    termination=TerminationProfile(finish="accepted_then_played", timeout_s=600, cancel_wait_s=10,
                                   retry_request_errors=True, preserve_after_cleanup_error=True,
                                   live_during_cancel_wait=False, max_failed_responses=1,
                                   empty_finish_reply=("qwen_realtime",)),
)

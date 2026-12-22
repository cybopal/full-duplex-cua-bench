"""The benchmark's contract: the interfaces and data types a third party implements or reads.

* Implement :class:`AgentSession` (:mod:`.agent`) to evaluate a system.
* Implement :class:`Environment` (:mod:`.environment`) and fill in a :class:`PlatformProfile` (:mod:`.profile`) to add
  a platform.
* :mod:`.task` is an item as the dataset holds it, :mod:`.trace` the vocabulary of a recorded trial, :mod:`.verdict`
  what scoring writes.

The names exported here are the stable surface. This package holds no behaviour of the benchmark and imports nothing
from the rest of ``duplexcua``; everything else imports the contracts from here.
"""
from .agent import (AgentEvent, AgentSession, AudioEnd, AudioFormat, AudioOut, ClockAnchor, ContentBlock, FrameLog,
                    HeardAudio, InputCommitted, InputTranscript, ModelError, Notice, Observation, ObservationPolicy,
                    OutputInterrupted, OutputTranscript, PlaybackProbe, ProviderError, ResponseAnnounced,
                    ResponseDone, ResponseStarted, SessionClosed, SessionConfig, SessionError, SessionInfo,
                    SessionRecord, SpeechStarted, SpeechStopped, ToolCall, ToolCallCancelled, ToolCallEvent,
                    ToolDelivery, ToolResult, ToolResultAcknowledged, ToolSpec, TrialPolicy, Usage, UsageUpdate,
                    text_block, text_of)
from .environment import (ActionGate, ActionObserver, ActionOutcome, ActionStart, CheckResult, EnvObservation,
                          Environment, EnvironmentFailure, SetupInvalid, TrialEvidence, Execution, FinalState, Health, PageIdentity, PageProbes, PageRead, Rejection,
                          ResetInfo, RuleValue, StateSample, SuiteUnavailable, TraceSink, TrialClock)
from .profile import (AskProfile, AudioProfile, BudgetProfile, PlatformProfile, ReminderProfile, SimulatorProfile,
                      TerminationProfile, TriggerProfile)
from .task import INTERJECTION_TYPES, ITEM_TYPES, LANGUAGES, REQUIRED_EXPECT, SUITES, CardError, ItemCard, item_digest
from .trace import (CAPABILITIES, CAP_INPUT_RECEIPTS, CAP_PLAYBACK, CLOCK_ENGINE, CLOCK_GUEST, CLOCK_HOST, CORE_KINDS,
                    HEADER_KIND, STAGES, TRACE_VERSION, Event, TraceHeader, is_extension)
from .verdict import Report, ResponseStatus, Verdict

from .voice import Activity, At, ClockSync, LinkEvent, Receipt, SpeechSpan, VoiceLink, VoiceRuntime

__all__ = ["Activity", "At", "ClockSync", "LinkEvent", "Receipt", "SpeechSpan", "VoiceLink", "VoiceRuntime",
           "CAPABILITIES", "CAP_INPUT_RECEIPTS", "CAP_PLAYBACK", "CLOCK_ENGINE", "CLOCK_GUEST", "CLOCK_HOST",
           "CORE_KINDS", "HEADER_KIND", "INTERJECTION_TYPES", "ITEM_TYPES", "LANGUAGES", "REQUIRED_EXPECT", "STAGES",
           "SUITES", "TRACE_VERSION", "ActionGate", "ActionObserver", "ActionOutcome", "ActionStart", "AgentEvent",
           "AgentSession", "AskProfile", "AudioEnd", "AudioFormat", "AudioOut", "AudioProfile", "BudgetProfile",
           "CardError", "CheckResult", "ClockAnchor", "ContentBlock", "EnvObservation", "Environment", "EnvironmentFailure", "SetupInvalid", "TrialEvidence", "Event",
           "Execution", "FinalState", "FrameLog", "Health", "HeardAudio", "InputCommitted", "InputTranscript",
           "ItemCard", "ModelError", "Notice", "Observation", "ObservationPolicy", "OutputInterrupted",
           "OutputTranscript", "PageIdentity", "PageProbes", "PageRead", "PlatformProfile", "PlaybackProbe",
           "ProviderError", "Rejection", "ReminderProfile", "Report", "ResetInfo", "ResponseAnnounced",
           "ResponseDone", "ResponseStarted", "ResponseStatus", "RuleValue", "SessionClosed", "SessionConfig",
           "SessionError", "SessionInfo", "SessionRecord", "SimulatorProfile", "SpeechStarted", "SpeechStopped",
           "StateSample", "SuiteUnavailable", "TerminationProfile", "ToolCall", "ToolCallCancelled", "ToolCallEvent",
           "ToolDelivery", "ToolResult", "ToolResultAcknowledged", "ToolSpec", "TraceHeader", "TraceSink",
           "TrialClock", "TrialPolicy", "TriggerProfile", "Usage", "UsageUpdate", "Verdict", "is_extension",
           "item_digest", "text_block", "text_of"]

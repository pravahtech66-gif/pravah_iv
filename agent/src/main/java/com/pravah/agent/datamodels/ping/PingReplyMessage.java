package com.pravah.agent.datamodels.ping;

import java.time.Instant;
import java.util.UUID;

public record PingReplyMessage(
        UUID requestId,
        int status,
        Instant boxTime) {}

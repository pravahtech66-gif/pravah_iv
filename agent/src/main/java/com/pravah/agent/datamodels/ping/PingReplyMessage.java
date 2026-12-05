package com.pravah.agent.datamodels.ping;

import java.time.Instant;

public record PingReplyMessage(
        String requestId,
        int status,
        Instant boxTime) {}

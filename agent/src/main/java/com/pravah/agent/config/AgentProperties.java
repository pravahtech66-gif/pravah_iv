package com.pravah.agent.config;

import org.springframework.boot.context.properties.ConfigurationProperties;

@ConfigurationProperties("pravah.agent")
public record AgentProperties(
        String boxId,
        String iotEndpoint,
        String certificatePath,
        String privateKeyPath) {}

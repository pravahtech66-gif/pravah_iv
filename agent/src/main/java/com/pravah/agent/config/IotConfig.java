package com.pravah.agent.config;

import com.pravah.agent.iot.AwsIotMqttClient;
import com.pravah.agent.iot.IotMqttClient;
import java.time.Clock;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

@Configuration
public class IotConfig {

    @Bean
    public IotMqttClient iotMqttClient(AgentProperties properties) {
        requireSetting(properties.boxId(), "PRAVAH_BOX_ID");
        requireSetting(properties.iotEndpoint(), "PRAVAH_IOT_ENDPOINT");
        requireSetting(properties.certificatePath(), "PRAVAH_IOT_CERTIFICATE_PATH");
        requireSetting(properties.privateKeyPath(), "PRAVAH_IOT_PRIVATE_KEY_PATH");
        return new AwsIotMqttClient(properties);
    }

    @Bean
    public Clock clock() {
        return Clock.systemUTC();
    }

    private static void requireSetting(String value, String environmentVariable) {
        if (value == null || value.isBlank()) {
            throw new IllegalStateException(
                    "Missing setting: environment variable " + environmentVariable + " must be set");
        }
    }
}

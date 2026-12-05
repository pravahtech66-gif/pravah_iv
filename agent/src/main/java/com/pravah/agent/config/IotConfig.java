package com.pravah.agent.config;

import com.pravah.agent.iot.AwsIotMqttClient;
import com.pravah.agent.iot.IotMqttClient;
import java.time.Clock;
import java.util.regex.Pattern;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

@Configuration
public class IotConfig {

    private static final Pattern THING_NAME = Pattern.compile("[a-zA-Z0-9:_-]{1,128}");

    @Bean
    public IotMqttClient iotMqttClient(AgentProperties properties) {
        requireSetting(properties.boxId(), "PRAVAH_BOX_ID");
        requireSetting(properties.iotEndpoint(), "PRAVAH_IOT_ENDPOINT");
        requireSetting(properties.certificatePath(), "PRAVAH_IOT_CERTIFICATE_PATH");
        requireSetting(properties.privateKeyPath(), "PRAVAH_IOT_PRIVATE_KEY_PATH");
        requireThingName(properties.boxId());
        return new AwsIotMqttClient(properties);
    }

    @Bean
    public Clock clock() {
        return Clock.systemUTC();
    }

    private static void requireThingName(String boxId) {
        if (!THING_NAME.matcher(boxId).matches()) {
            throw new IllegalStateException(
                    "PRAVAH_BOX_ID must be the box's IoT thing name: 1 to 128 letters, digits,"
                            + " colons, underscores or hyphens");
        }
    }

    private static void requireSetting(String value, String environmentVariable) {
        if (value == null || value.isBlank()) {
            throw new IllegalStateException(
                    "Missing setting: environment variable " + environmentVariable + " must be set");
        }
    }
}

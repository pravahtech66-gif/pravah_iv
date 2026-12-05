package com.pravah.agent.config;

import static org.assertj.core.api.Assertions.assertThatThrownBy;

import org.junit.jupiter.api.Test;

class IotConfigTest {

    @Test
    void aBoxIdThatIsNotAThingNameStopsStartup() {
        AgentProperties properties = new AgentProperties("box+01", "endpoint", "cert", "key");

        assertThatThrownBy(() -> new IotConfig().iotMqttClient(properties))
                .isInstanceOf(IllegalStateException.class)
                .hasMessageContaining("PRAVAH_BOX_ID");
    }
}

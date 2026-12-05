package com.pravah.agent.iot;

import static org.assertj.core.api.Assertions.assertThat;

import org.junit.jupiter.api.Test;

class AwsIotMqttClientTopicMatchingTest {

    @Test
    void anExactFilterMatchesOnlyItsOwnTopic() {
        assertThat(AwsIotMqttClient.topicMatchesFilter("pravah/boxes/a/ping/request", "pravah/boxes/a/ping/request"))
                .isTrue();
        assertThat(AwsIotMqttClient.topicMatchesFilter("pravah/boxes/b/ping/request", "pravah/boxes/a/ping/request"))
                .isFalse();
    }

    @Test
    void plusMatchesExactlyOneLevel() {
        assertThat(AwsIotMqttClient.topicMatchesFilter("pravah/boxes/box-01/ping/request", "pravah/boxes/+/ping/request"))
                .isTrue();
        assertThat(AwsIotMqttClient.topicMatchesFilter("pravah/boxes/a/b/ping/request", "pravah/boxes/+/ping/request"))
                .isFalse();
    }

    @Test
    void hashMatchesEverythingBelowIt() {
        assertThat(AwsIotMqttClient.topicMatchesFilter("pravah/boxes/box-01/ping/request", "pravah/boxes/#")).isTrue();
        assertThat(AwsIotMqttClient.topicMatchesFilter("pravah/other", "pravah/boxes/#")).isFalse();
    }

    @Test
    void aLongerTopicDoesNotMatchAShorterFilter() {
        assertThat(AwsIotMqttClient.topicMatchesFilter("pravah/boxes/a/ping/request/extra", "pravah/boxes/+/ping/request"))
                .isFalse();
    }
}

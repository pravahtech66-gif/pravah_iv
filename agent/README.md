# Pravah box agent

A small Java service that runs on each field box PC. It keeps an MQTT connection open to AWS IoT Core
and answers pings: when the platform publishes a request on `pravah/boxes/{boxId}/ping/request`, the
agent publishes `{requestId, status: 200, boxTime}` on `pravah/boxes/{boxId}/ping/reply`. A request that
is not valid JSON, or has no `requestId`, gets no reply. The topics and payloads are defined in
[`docs/MQTT_CONTRACT.md`](../docs/MQTT_CONTRACT.md).

## Settings

| Environment variable | Meaning |
|---|---|
| `PRAVAH_BOX_ID` | The box's IoT thing name: its registry UUID once registered, any valid thing name before that. Used as the MQTT client ID and in the topic names. |
| `PRAVAH_IOT_ENDPOINT` | The AWS IoT Core data endpoint. |
| `PRAVAH_IOT_CERTIFICATE_PATH` | Path to the box's X.509 certificate. |
| `PRAVAH_IOT_PRIVATE_KEY_PATH` | Path to the certificate's private key. |

All four are required. If one is blank the agent refuses to start and names the variable.
An example file is in [`deploy/agent.env.example`](../deploy/agent.env.example), and the systemd unit
is [`deploy/pravah-agent.service`](../deploy/pravah-agent.service).

## Build and run

```
./mvnw package
java -jar target/pravah-agent.jar
```

## Design notes

The rationale for the agent's design lives in [`docs/CONTEXT.md`](../docs/CONTEXT.md), under the `agent/` files.

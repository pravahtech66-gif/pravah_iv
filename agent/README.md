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

- **MQTT 5.** It is what the platform client already uses, on the same AWS IoT Device SDK version
  (1.34.1), so both ends of the contract behave alike.
- **Resubscribe on every connection.** The session starts clean each time, so the broker forgets
  subscriptions when the connection drops. Subscribing only once would leave a box that has
  reconnected after a network blip silently deaf to pings, and it would look offline.
- **QoS 1.** Payloads are tiny, and a lost request or reply would read as a box being down.
- **The SDK retries on its own.** The client is started once and never stopped until shutdown, so a box
  that boots without network connects when the network arrives.
- **Injected clock.** `boxTime` comes from a `java.time.Clock` bean so tests can fix the time.
- **Web is off.** The agent only makes outbound connections and exposes no port, so there is no web
  server, which also saves memory on an 8 GB box that has other work to do. Field boxes sit behind
  carrier-grade NAT and are unreachable from outside anyway.

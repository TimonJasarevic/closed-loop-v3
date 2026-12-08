"""How the closed loop's services run (rule P2): each is a component that reacts to messages and to
the passing of time, and talks to the others only through Kafka.

A component never reads the clock: it gets `now`. So the same code runs under Kafka with the wall
clock (`run_with_kafka`) and in tests or offline test runs with a simulated clock
(scripts/closed_loop_testrun.py).
"""

import logging
import signal
from datetime import UTC, datetime
from typing import Any, Protocol

from odt_common.config import AppConfig

logger = logging.getLogger(__name__)

# (logical topic, message, key): a message a component sends; config.TOPICS names the topics
Out = tuple[str, dict[str, Any], str | None]


class Component(Protocol):
    """A closed-loop service."""

    topics: list[str]  # logical names of the topics it reads

    def on_message(self, topic: str, value: dict[str, Any], now: datetime) -> list[Out]: ...

    def tick(self, now: datetime) -> list[Out]: ...


def run_with_kafka(
    component: Component, config: AppConfig, group_id: str, tick_s: float = 1.0
) -> None:
    """Feed the component its topics and the wall clock, and publish what it sends, until SIGTERM.

    Each service has its own consumer group and resumes where it stopped; a restarted service
    rebuilds what it needs from the messages that follow (rule: restart, rebuild from Kafka)."""
    from odt_common.utils.kafka import get_kafka_consumer, get_kafka_producer

    names = {logical: topic.name for logical, topic in config.kafka.topics.items()}
    logical_of = {name: logical for logical, name in names.items()}
    consumer = get_kafka_consumer([names[t] for t in component.topics], group_id=group_id)
    producer = get_kafka_producer()
    stopping = []
    signal.signal(signal.SIGTERM, lambda *_: stopping.append(True))
    logger.info(f"{group_id}: reading {component.topics}")

    def publish(outs: list[Out]) -> None:
        for logical, value, key in outs:
            producer.send(names[logical], key=key, value=value)
        if outs:
            producer.flush()

    try:
        while not stopping:
            for records in consumer.poll(timeout_ms=int(tick_s * 1000)).values():
                for record in records:
                    now = datetime.now(UTC)
                    try:
                        publish(component.on_message(logical_of[record.topic], record.value, now))
                    except Exception:  # a bad message must not stop the loop
                        logger.exception(f"{group_id}: failed on a {record.topic} message")
            publish(component.tick(datetime.now(UTC)))
    except KeyboardInterrupt:
        pass
    finally:
        consumer.close()
        producer.close()

"""Broker 投递与保守错误分类（Task 3）。

Handler 在调用 :func:`dispatch_actor_message` 前发生的 payload/作用域/领域预检异常
属于 ``handler_pre_dispatch_failed``；只有本模块的 :class:`BrokerDispatchRejected`
映射 ``broker_dispatch_failed``，其余发送阶段异常统一由调用方映射
``dispatch_outcome_unknown``。发送超时、连接中断等无法证明 Broker 未接收的结果
绝不归类为明确拒绝（设计 §10.2）。
"""

from __future__ import annotations

from dramatiq.errors import ActorNotFound, BrokerConnectionError, QueueNotFound


class BrokerDispatchRejected(RuntimeError):
    """Broker 明确拒绝或未接收消息（Actor/Queue 不存在），可确认消息未入队。"""


class BrokerDispatchOutcomeUnknown(RuntimeError):
    """发送超时、连接中断或未知异常，无法确认 Broker 是否接收消息。"""


def dispatch_actor_message(actor, *args, **kwargs):
    try:
        return actor.send(*args, **kwargs)
    except (ActorNotFound, QueueNotFound) as exc:
        raise BrokerDispatchRejected("broker rejected actor or queue") from exc
    except (BrokerConnectionError, TimeoutError, ConnectionError, OSError) as exc:
        raise BrokerDispatchOutcomeUnknown("broker delivery outcome is unknown") from exc
    except Exception as exc:
        raise BrokerDispatchOutcomeUnknown("broker delivery outcome is unknown") from exc

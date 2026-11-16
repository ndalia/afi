import logging

# The worker logs every simulated timeout and outage; the assertions are the evidence.
logging.getLogger("gateway.workers.worker").setLevel(logging.CRITICAL)

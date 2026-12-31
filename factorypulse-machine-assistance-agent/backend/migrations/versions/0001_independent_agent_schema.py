"""Create the independent machine assistance agent schema."""

from alembic import op

from agent_app.models import Base

revision = "0001_independent_agent_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    Base.metadata.create_all(bind=op.get_bind())


def downgrade() -> None:
    raise RuntimeError("The initial schema downgrade is disabled to protect historical agent records.")

"""Studio profiles and sampling progress."""
from alembic import op
import sqlalchemy as sa

revision = "0002_studio"
down_revision = "0001"


def upgrade():
    op.add_column("users", sa.Column("nickname", sa.String(32)))
    op.add_column("users", sa.Column("avatar", sa.String()))
    op.add_column("users", sa.Column("disabled", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("jobs", sa.Column("sample_step", sa.Integer()))


def downgrade():
    op.drop_column("jobs", "sample_step")
    for field in ("disabled", "avatar", "nickname"):
        op.drop_column("users", field)

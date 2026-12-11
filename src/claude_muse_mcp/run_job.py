"""`python -m claude_muse_mcp.run_job ID`: runs a job that was already registered."""
import sys

from claude_muse_mcp.jobs import Jobs

if __name__ == "__main__":
    Jobs.from_env().run(sys.argv[1])

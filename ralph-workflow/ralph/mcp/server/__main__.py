from ralph.agents._broker_secret_pipe import receive_broker_secret
from ralph.mcp.server._process_secrecy import protect_broker_secret

if __name__ == "__main__":
    receive_broker_secret()
    protect_broker_secret()

    from ralph.mcp.server.runtime import main

    main()

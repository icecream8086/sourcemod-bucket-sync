#pragma semicolon 1
#pragma newdecls required

#include <sourcemod>

public Plugin myinfo =
{
    name = "Bucket Sync",
    author = "Anne",
    description = "Explicit empty-server map sync from object storage",
    version = "0.1.0",
    url = ""
};

native int BucketSync_Start(int force);
native int BucketSync_Cancel();
native int BucketSync_Status(char[] buffer, int maxlen);
native int BucketSync_Reload();
native int BucketSync_HasPlayers();
native int BucketSync_Clean();
native int BucketSync_FileCount();
native int BucketSync_FileStatus(int index, char[] buffer, int maxlen);
native int BucketSync_Prune();
native int BucketSync_LastError(char[] buffer, int maxlen);

public void OnPluginStart()
{
    RegServerCmd("sync", Command_SyncServer,
                 "sync | sync force | sync cancel | sync help");
    RegConsoleCmd("sm_sync", Command_Sync,
                  "sync | sync force | sync cancel | sync help", ADMFLAG_CONFIG);
}

public Action Command_SyncServer(int args)
{
    return HandleSync(0, args, true);
}

public Action Command_Sync(int client, int args)
{
    return HandleSync(client, args, false);
}

Action HandleSync(int client, int args, bool server_console)
{
    char arg[32];
    GetCmdArg(1, arg, sizeof(arg));

    if (StrEqual(arg, "help", false) || StrEqual(arg, "?", false))
    {
        ReplyToCommand(client, "[bucket-sync] sync           - start when empty");
        ReplyToCommand(client, "[bucket-sync] sync force     - ignore empty/idle gate");
        ReplyToCommand(client, "[bucket-sync] sync cancel    - stop and keep partial files");
        ReplyToCommand(client, "[bucket-sync] sync clean     - remove .part/.bitmap of configured files");
        ReplyToCommand(client, "[bucket-sync] sync prune     - remove already-downloaded target files");
        ReplyToCommand(client, "[bucket-sync] sync status    - overall + per-map status");
        ReplyToCommand(client, "[bucket-sync] sync help      - this text");
        ReplyToCommand(client, "[bucket-sync] config: addons/sourcemod/configs/bucket_sync.toml");
        return Plugin_Handled;
    }

    if (StrEqual(arg, "cancel", false) || StrEqual(arg, "stop", false))
    {
        BucketSync_Cancel();
        ReplyToCommand(client, "[bucket-sync] cancel requested");
        return Plugin_Handled;
    }

    if (StrEqual(arg, "clean", false) || StrEqual(arg, "cleanup", false))
    {
        int queued = BucketSync_Clean();
        if (queued < 0)
            ReplyToCommand(client, "[bucket-sync] clean refused: sync is running");
        else
            ReplyToCommand(client, "[bucket-sync] clean queued; see server log");
        return Plugin_Handled;
    }

    if (StrEqual(arg, "prune", false))
    {
        int queued = BucketSync_Prune();
        if (queued < 0)
            ReplyToCommand(client, "[bucket-sync] prune refused: sync is running");
        else
            ReplyToCommand(client, "[bucket-sync] prune queued; see server log");
        return Plugin_Handled;
    }

    if (StrEqual(arg, "force", false))
    {
        StartSync(client, 1);
        return Plugin_Handled;
    }

    if (arg[0] != '\0' && !StrEqual(arg, "status", false))
    {
        ReplyToCommand(client, "[bucket-sync] unknown argument '%s'; try sync help", arg);
        return Plugin_Handled;
    }

    if (StrEqual(arg, "status", false))
    {
        PrintStatus(client);
        char line[512];
        int count = BucketSync_FileCount();
        for (int i = 0; i < count; ++i)
        {
            line[0] = '\0';
            if (BucketSync_FileStatus(i, line, sizeof(line)) != 0)
                ReplyToCommand(client, "%s", line);
        }
        char error[256];
        error[0] = '\0';
        BucketSync_LastError(error, sizeof(error));
        if (error[0] != '\0')
            ReplyToCommand(client, "[bucket-sync] last error: %s", error);
        return Plugin_Handled;
    }

    StartSync(client, 0);
    return Plugin_Handled;
}

void StartSync(int client, int force)
{
    int result = BucketSync_Start(force);
    if (result == 1)
    {
        ReplyToCommand(client, "[bucket-sync] started%s",
                       force != 0 ? " (forced)" : "");
        return;
    }
    if (result == 2)
    {
        ReplyToCommand(client, "[bucket-sync] already running");
        PrintStatus(client);
        return;
    }
    if (result == 0)
    {
        ReplyToCommand(client, "[bucket-sync] refused: players are on the server (use sync force)");
        return;
    }
    ReplyToCommand(client, "[bucket-sync] start failed; check the SourceMod error log");
}

void PrintStatus(int client)
{
    char status[256];
    BucketSync_Status(status, sizeof(status));
    ReplyToCommand(client, "%s", status);
}

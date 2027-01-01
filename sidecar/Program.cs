using System.Collections.Concurrent;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;
using FlaUI.UIA3;

namespace DeskFlow.Sidecar;

internal static class Program
{
    private const string Version = "0.1.0";

    // DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
    [DllImport("user32.dll")]
    private static extern bool SetProcessDpiAwarenessContext(IntPtr dpiContext);

    private static string EnableDpiAwareness()
    {
        try
        {
            if (SetProcessDpiAwarenessContext(new IntPtr(-4)))
            {
                return "per_monitor_v2";
            }
        }
        catch { }
        return "default";
    }

    private static int Main()
    {
        Console.InputEncoding = new UTF8Encoding(false);
        string dpiMode = EnableDpiAwareness();

        var transport = new JsonRpcTransport();
        var workQueue = new BlockingCollection<Action>();
        var uiaReady = new ManualResetEventSlim(false);

        UIA3Automation? automation = null;
        Inspector? inspector = null;
        Player? player = null;
        Recorder? recorder = null;

        // Dedicated STA thread for all FlaUI / COM UIA operations.
        var staThread = new Thread(() =>
        {
            automation = new UIA3Automation();
            inspector = new Inspector(automation);
            player = new Player(automation);
            recorder = new Recorder(transport, action =>
            {
                if (!workQueue.IsAddingCompleted)
                {
                    workQueue.Add(action);
                }
            }, inspector);
            uiaReady.Set();

            foreach (var job in workQueue.GetConsumingEnumerable())
            {
                try
                {
                    job();
                }
                catch (Exception ex)
                {
                    Log.Error($"STA worker exception: {ex.Message}");
                }
            }

            recorder?.Dispose();
            automation?.Dispose();
        })
        {
            IsBackground = true,
            Name = "DeskFlow.UiaStaWorker",
        };
        staThread.SetApartmentState(ApartmentState.STA);
        staThread.Start();

        if (!uiaReady.Wait(TimeSpan.FromSeconds(5)))
        {
            Log.Error("Timed out initializing UIA3 STA worker thread.");
            return 1;
        }

        Log.Info($"DeskFlow.Sidecar v{Version} started (pid={Environment.ProcessId}, dpi={dpiMode})");

        bool running = true;
        string? line;
        while (running && (line = Console.In.ReadLine()) is not null)
        {
            if (string.IsNullOrWhiteSpace(line)) continue;

            JsonDocument doc;
            try
            {
                doc = JsonDocument.Parse(line);
            }
            catch (JsonException ex)
            {
                transport.SendError(null, JsonRpcErrorCodes.ParseError, $"Invalid JSON: {ex.Message}");
                continue;
            }

            using (doc)
            {
                var root = doc.RootElement;
                JsonElement? id = root.TryGetProperty("id", out var idProp) ? idProp.Clone() : null;
                string? method = root.TryGetProperty("method", out var mProp) ? mProp.GetString() : null;
                JsonElement paramsEl = root.TryGetProperty("params", out var pProp) ? pProp.Clone() : default;

                if (string.IsNullOrWhiteSpace(method))
                {
                    transport.SendError(id, JsonRpcErrorCodes.InvalidRequest, "Missing method");
                    continue;
                }

                if (method == "ping")
                {
                    transport.SendResult(id, new Dictionary<string, object?>
                    {
                        ["status"] = "ok",
                        ["version"] = Version,
                        ["pid"] = Environment.ProcessId,
                        ["dpi_awareness"] = dpiMode,
                    });
                    continue;
                }

                if (method == "shutdown")
                {
                    recorder?.Stop();
                    transport.SendResult(id, new Dictionary<string, object?> { ["ok"] = true });
                    running = false;
                    continue;
                }

                // Dispatch UIA/hook methods onto the dedicated STA thread.
                workQueue.Add(() =>
                {
                    try
                    {
                        object? result = method switch
                        {
                            "inspect_point" => HandleInspectPoint(inspector!, paramsEl),
                            "start_recording" => HandleStartRecording(recorder!),
                            "stop_recording" => HandleStopRecording(recorder!),
                            "execute_step" => HandleExecuteStep(player!, paramsEl),
                            "check_selector" => HandleCheckSelector(player!, paramsEl),
                            _ => throw new RpcException(JsonRpcErrorCodes.MethodNotFound, $"Method not found: {method}"),
                        };
                        transport.SendResult(id, result);
                    }
                    catch (RpcException ex)
                    {
                        transport.SendError(id, ex.Code, ex.Message, ex.ErrorData);
                    }
                    catch (Exception ex)
                    {
                        Log.Error($"Handler '{method}' failed: {ex}");
                        transport.SendError(id, JsonRpcErrorCodes.InternalError, ex.Message);
                    }
                });
            }
        }

        recorder?.Stop();
        workQueue.CompleteAdding();
        staThread.Join(TimeSpan.FromSeconds(3));
        Log.Info("DeskFlow.Sidecar exiting cleanly.");
        return 0;
    }

    private static object HandleInspectPoint(Inspector inspector, JsonElement p)
    {
        if (p.ValueKind != JsonValueKind.Object || !p.TryGetProperty("x", out var xEl) || !p.TryGetProperty("y", out var yEl))
        {
            throw new RpcException(JsonRpcErrorCodes.InvalidParams, "inspect_point requires integer params 'x' and 'y'");
        }
        return inspector.InspectPoint(xEl.GetInt32(), yEl.GetInt32());
    }

    private static object HandleStartRecording(Recorder recorder)
    {
        recorder.Start();
        return new Dictionary<string, object?> { ["recording"] = recorder.IsRecording };
    }

    private static object HandleStopRecording(Recorder recorder)
    {
        recorder.Stop();
        return new Dictionary<string, object?> { ["recording"] = recorder.IsRecording };
    }

    private static object HandleExecuteStep(Player player, JsonElement p)
    {
        if (p.ValueKind != JsonValueKind.Object)
        {
            throw new RpcException(JsonRpcErrorCodes.InvalidParams, "execute_step requires an object params payload");
        }
        string action = p.TryGetProperty("action", out var aEl) ? (aEl.GetString() ?? "") : "";
        var selectors = ParseSelectors(p);
        string? value = p.TryGetProperty("value", out var vEl) && vEl.ValueKind == JsonValueKind.String ? vEl.GetString() : null;
        string? windowTitle = p.TryGetProperty("window_title", out var wEl) && wEl.ValueKind == JsonValueKind.String ? wEl.GetString() : null;
        int timeoutMs = p.TryGetProperty("timeout_ms", out var tEl) && tEl.TryGetInt32(out int t) ? t : 10000;
        return player.ExecuteStep(action, selectors, value, windowTitle, timeoutMs);
    }

    private static object HandleCheckSelector(Player player, JsonElement p)
    {
        if (p.ValueKind != JsonValueKind.Object)
        {
            throw new RpcException(JsonRpcErrorCodes.InvalidParams, "check_selector requires an object params payload");
        }
        var selectors = ParseSelectors(p);
        string? windowTitle = p.TryGetProperty("window_title", out var wEl) && wEl.ValueKind == JsonValueKind.String ? wEl.GetString() : null;
        int timeoutMs = p.TryGetProperty("timeout_ms", out var tEl) && tEl.TryGetInt32(out int t) ? t : 5000;
        return player.CheckSelector(selectors, windowTitle, timeoutMs);
    }

    private static List<SelectorDto> ParseSelectors(JsonElement p)
    {
        if (!p.TryGetProperty("selectors", out var sEl) || sEl.ValueKind != JsonValueKind.Array)
        {
            return new List<SelectorDto>();
        }
        return JsonSerializer.Deserialize<List<SelectorDto>>(sEl.GetRawText(), JsonRpcTransport.JsonOptions)
               ?? new List<SelectorDto>();
    }
}

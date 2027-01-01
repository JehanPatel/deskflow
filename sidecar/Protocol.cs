using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace DeskFlow.Sidecar;

internal static class Log
{
    private static readonly object _lock = new();

    public static void Info(string message) => Write("INFO", message);
    public static void Warn(string message) => Write("WARN", message);
    public static void Error(string message) => Write("ERROR", message);

    private static void Write(string level, string message)
    {
        lock (_lock)
        {
            Console.Error.WriteLine($"[{DateTimeOffset.UtcNow:O}] [{level}] {message}");
        }
    }
}

internal static class JsonRpcErrorCodes
{
    public const int ParseError = -32700;
    public const int InvalidRequest = -32600;
    public const int MethodNotFound = -32601;
    public const int InvalidParams = -32602;
    public const int InternalError = -32603;

    public const int ElementNotFound = -32001;
    public const int WindowNotFound = -32002;
    public const int ActionFailed = -32003;
    public const int Timeout = -32004;
}

internal sealed class RpcException : Exception
{
    public int Code { get; }
    public object? ErrorData { get; }

    public RpcException(int code, string message, object? data = null) : base(message)
    {
        Code = code;
        ErrorData = data;
    }
}

internal sealed class SelectorDto
{
    [JsonPropertyName("strategy")]
    public string Strategy { get; set; } = string.Empty;

    [JsonPropertyName("value")]
    public string Value { get; set; } = string.Empty;

    [JsonPropertyName("score")]
    public double Score { get; set; }
}

internal sealed class BoundsDto
{
    [JsonPropertyName("x")]
    public int X { get; set; }

    [JsonPropertyName("y")]
    public int Y { get; set; }

    [JsonPropertyName("width")]
    public int Width { get; set; }

    [JsonPropertyName("height")]
    public int Height { get; set; }
}

internal sealed class AppContextDto
{
    [JsonPropertyName("process_name")]
    public string ProcessName { get; set; } = string.Empty;

    [JsonPropertyName("window_title")]
    public string WindowTitle { get; set; } = string.Empty;

    [JsonPropertyName("url")]
    public string? Url { get; set; }

    [JsonPropertyName("is_elevated")]
    public bool IsElevated { get; set; }
}

internal sealed class ElementInfoDto
{
    [JsonPropertyName("app_context")]
    public AppContextDto AppContext { get; set; } = new();

    [JsonPropertyName("name")]
    public string Name { get; set; } = string.Empty;

    [JsonPropertyName("automation_id")]
    public string AutomationId { get; set; } = string.Empty;

    [JsonPropertyName("control_type")]
    public string ControlType { get; set; } = string.Empty;

    [JsonPropertyName("class_name")]
    public string ClassName { get; set; } = string.Empty;

    [JsonPropertyName("is_password")]
    public bool IsPassword { get; set; }

    [JsonPropertyName("bounds")]
    public BoundsDto Bounds { get; set; } = new();

    [JsonPropertyName("selectors")]
    public List<SelectorDto> Selectors { get; set; } = new();
}

internal sealed class JsonRpcTransport
{
    private static readonly UTF8Encoding Utf8NoBom = new(false);
    private readonly StreamWriter _writer;
    private readonly object _writeLock = new();

    public static readonly JsonSerializerOptions JsonOptions = new()
    {
        DefaultIgnoreCondition = JsonIgnoreCondition.Never,
        PropertyNamingPolicy = null,
        WriteIndented = false,
    };

    public JsonRpcTransport()
    {
        _writer = new StreamWriter(Console.OpenStandardOutput(), Utf8NoBom)
        {
            AutoFlush = true,
            NewLine = "\n",
        };
    }

    public void SendResult(JsonElement? id, object? result)
    {
        var payload = new Dictionary<string, object?>
        {
            ["jsonrpc"] = "2.0",
            ["id"] = id,
            ["result"] = result,
        };
        WriteLine(payload);
    }

    public void SendError(JsonElement? id, int code, string message, object? data = null)
    {
        var error = new Dictionary<string, object?>
        {
            ["code"] = code,
            ["message"] = message,
        };
        if (data is not null)
        {
            error["data"] = data;
        }
        var payload = new Dictionary<string, object?>
        {
            ["jsonrpc"] = "2.0",
            ["id"] = id,
            ["error"] = error,
        };
        WriteLine(payload);
    }

    public void SendNotification(string method, object paramsObj)
    {
        var payload = new Dictionary<string, object?>
        {
            ["jsonrpc"] = "2.0",
            ["method"] = method,
            ["params"] = paramsObj,
        };
        WriteLine(payload);
    }

    private void WriteLine(object payload)
    {
        string json = JsonSerializer.Serialize(payload, JsonOptions);
        lock (_writeLock)
        {
            _writer.WriteLine(json);
        }
    }
}

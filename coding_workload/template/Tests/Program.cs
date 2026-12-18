using NUnitLite;

// Self-hosted NUnit runner: no test SDK or adapter packages needed.
public static class Program
{
    public static int Main(string[] args) => new AutoRun(typeof(Program).Assembly).Execute(args);
}

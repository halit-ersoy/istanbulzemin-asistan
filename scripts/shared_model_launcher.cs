using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

internal static class SharedModelLauncher
{
    [STAThread]
    private static void Main()
    {
        try
        {
            string directory = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "Istanbulzemin", "ModelPaylas");
            Directory.CreateDirectory(directory);
            string application = Path.Combine(directory, "Istanbulzemin-Model-Paylas.pyw");
            string temporary = application + "." + Guid.NewGuid().ToString("N");
            try
            {
                using (Stream payload = Assembly.GetExecutingAssembly().GetManifestResourceStream("ModelPaylas"))
                using (FileStream target = File.Create(temporary))
                    payload.CopyTo(target);
                if (File.Exists(application))
                    File.Replace(temporary, application, null);
                else
                    File.Move(temporary, application);
            }
            finally
            {
                if (File.Exists(temporary)) File.Delete(temporary);
            }
            string launcher = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.Windows), "pyw.exe");
            string arguments = "-3 \"" + application + "\"";
            if (!File.Exists(launcher))
            {
                launcher = "pythonw.exe";
                arguments = "\"" + application + "\"";
            }
            Process.Start(new ProcessStartInfo(launcher, arguments)
            {
                UseShellExecute = false, CreateNoWindow = true, WorkingDirectory = directory
            });
        }
        catch (Exception)
        {
            MessageBox.Show(
                "Model paylaşım penceresi açılamadı. Bu bilgisayarda Python 3 ve Tk desteğinin kurulu olduğunu kontrol edin.",
                "İstanbulzemin · Model Paylaş", MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
    }
}

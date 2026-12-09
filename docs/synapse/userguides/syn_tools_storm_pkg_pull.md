<a id="syn-tools-storm-pkg-pull"></a>


# storm.pkg.pull

The Synapse `storm.pkg.pull` tool saves a Vertex Hub power-up as a zip file, to be carried to an air-gapped Cortex and loaded there with [`synapse.tools.storm.pkg.load`](syn_tools_storm_pkg_load.md). Run it on a machine which can reach the Vertex Hub, giving it the iden of the deployment Vertex created for the air-gapped Cortex and the name of the power-up. The tool saves the Storm package and every file the package declares, checks each file against its SHA256, and decrypts nothing.

The zip file is named `<package>-<version>.zip`, with the `!` of a version epoch and the `+` of build metadata written as `_` (for example, `synapse-virustotal-3_2.0.0.zip`), and is only saved in the `--out` directory (default: the current directory) once it is complete. The tool prints the package name and version, and the size and SHA256 of the zip file. Record them with the transfer, and confirm them on the air-gapped side before loading the package.

## Syntax

`storm.pkg.pull` is executed using `python -m synapse.tools.storm.pkg.pull`. The command usage is as follows:

```mdshell
python -m synapse.tools.storm.pkg.pull -h
```

from pathlib import Path
html = Path("app/static/index.html").read_text(encoding="utf-8")
old_head = """  <title>Argos AD Importer</title>
  <script src=\"https://cdn.tailwindcss.com\"></script>
  <script>
    tailwind.config = {
      theme: {
        extend: {
          colors: {
            surface: { DEFAULT: \"#0f172a\", raised: \"#1e293b\", border: \"#334155\" },
          },
          fontFamily: { sans: [\"Inter\", \"Segoe UI\", \"system-ui\", \"sans-serif\"] },
        },
      },
    };
  </script>
  <link rel=\"icon\" type=\"image/svg+xml\" href=\"/static/favicon.svg?v=1\" />
  <link rel=\"stylesheet\" href=\"/static/styles.css?v=17\" />
</head>
<body class=\"h-full overflow-hidden bg-slate-950 text-slate-100 font-sans antialiased\">"""
new_head = Path("app/static/index.html").read_text(encoding="utf-8")  # placeholder

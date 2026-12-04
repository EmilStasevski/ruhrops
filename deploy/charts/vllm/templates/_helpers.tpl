{{- define "vllm.name" -}}{{ .Release.Name }}{{- end -}}
{{- define "vllm.labels" -}}
app.kubernetes.io/name: vllm
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/part-of: ruhrops
{{- end -}}

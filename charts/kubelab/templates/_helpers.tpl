{{- define "kubelab.selector" -}}
app.kubernetes.io/name: kubelab
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{- define "kubelab.labels" -}}
{{ include "kubelab.selector" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

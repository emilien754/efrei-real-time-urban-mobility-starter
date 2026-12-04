// Pipeline CI/CD de la branche dev : tests, SonarQube Cloud (Quality Gate bloquant),
// images Docker Hub taguées avec le commit, déploiement k3s et vérification.
// Déclenché par Poll SCM (toutes les 5 min, voir jenkins/casc.yaml).
pipeline {
    agent any

    options {
        timestamps()
        disableConcurrentBuilds()
        buildDiscarder(logRotator(numToKeepStr: '20'))
        timeout(time: 30, unit: 'MINUTES')
    }

    environment {
        REGISTRY        = 'docker.io/emilienmo'
        BACKEND_IMAGE   = "${REGISTRY}/urban-mobility-backend"
        DASHBOARD_IMAGE = "${REGISTRY}/urban-mobility-dashboard"
        NAMESPACE       = 'urban-mobility'
        SONAR_BRANCH    = 'dev'
        DASHBOARD_URL   = 'http://192.168.1.35:30851'
    }

    stages {
        stage('Checkout') {
            steps {
                checkout scm
                script {
                    env.GIT_SHORT = sh(script: 'git rev-parse --short HEAD', returnStdout: true).trim()
                    currentBuild.displayName = "#${env.BUILD_NUMBER} ${env.GIT_SHORT}"
                }
            }
        }

        stage('Préparation') {
            steps {
                // Python 3.12 (comme les images), dépendances de dev/CI + scanner Sonar
                sh '''
                    uv venv --python 3.12 --allow-existing .venv
                    uv pip install -p .venv -q -r requirements.txt pysonar
                '''
            }
        }

        stage('Tests') {
            steps {
                sh '''
                    .venv/bin/python -m pytest -q \
                        --junitxml=reports/junit.xml \
                        --cov=data_pipeline --cov=backend --cov=frontend \
                        --cov-report=xml:coverage.xml --cov-report=term
                '''
            }
            post {
                always {
                    junit 'reports/junit.xml'
                    archiveArtifacts artifacts: 'coverage.xml', allowEmptyArchive: true
                }
            }
        }

        stage('Analyse SonarQube') {
            steps {
                // sonar.qualitygate.wait=true : l'étape échoue si le Quality Gate n'est pas « Passed »
                withCredentials([string(credentialsId: 'sonar-token', variable: 'SONAR_TOKEN')]) {
                    sh '''
                        .venv/bin/pysonar \
                            --sonar-branch-name "$SONAR_BRANCH" \
                            --sonar-project-version "$GIT_SHORT" \
                            --skip-jre-provisioning
                    '''
                }
            }
        }

        stage('Build Docker') {
            steps {
                sh '''
                    podman-remote build -f backend/Dockerfile --build-arg GIT_COMMIT="$GIT_SHORT" \
                        -t "$BACKEND_IMAGE:$GIT_SHORT" -t "$BACKEND_IMAGE:dev" .
                    podman-remote build -f frontend/Dockerfile --build-arg GIT_COMMIT="$GIT_SHORT" \
                        -t "$DASHBOARD_IMAGE:$GIT_SHORT" -t "$DASHBOARD_IMAGE:dev" .
                '''
            }
        }

        stage('Publication Docker Hub') {
            steps {
                // Identifiants dans un fichier temporaire du workspace, supprimé juste après
                withCredentials([usernamePassword(credentialsId: 'dockerhub',
                                                  usernameVariable: 'HUB_USER',
                                                  passwordVariable: 'HUB_TOKEN')]) {
                    sh '''
                        AUTH="$WORKSPACE/.registry-auth.json"
                        trap 'rm -f "$AUTH"' EXIT
                        echo "$HUB_TOKEN" | podman-remote login --authfile "$AUTH" -u "$HUB_USER" --password-stdin docker.io
                        for image in "$BACKEND_IMAGE" "$DASHBOARD_IMAGE"; do
                            podman-remote push --authfile "$AUTH" "$image:$GIT_SHORT"
                            podman-remote push --authfile "$AUTH" "$image:dev"
                        done
                    '''
                }
            }
        }

        stage('Déploiement k3s') {
            steps {
                withCredentials([file(credentialsId: 'kubeconfig', variable: 'KUBECONFIG')]) {
                    sh '''
                        kubectl -n "$NAMESPACE" set image deployment/api api="$BACKEND_IMAGE:$GIT_SHORT"
                        kubectl -n "$NAMESPACE" set image deployment/dashboard dashboard="$DASHBOARD_IMAGE:$GIT_SHORT"
                        kubectl -n "$NAMESPACE" set image cronjob/collector collector="$BACKEND_IMAGE:$GIT_SHORT"
                    '''
                    script {
                        try {
                            sh '''
                                kubectl -n "$NAMESPACE" rollout status deployment/api --timeout=180s
                                kubectl -n "$NAMESPACE" rollout status deployment/dashboard --timeout=300s
                            '''
                        } catch (err) {
                            // La nouvelle version ne démarre pas : retour à la précédente
                            sh '''
                                kubectl -n "$NAMESPACE" rollout undo deployment/api
                                kubectl -n "$NAMESPACE" rollout undo deployment/dashboard
                            '''
                            error("Déploiement de ${env.GIT_SHORT} en échec : retour à la version précédente")
                        }
                    }
                }
            }
        }

        stage('Vérification') {
            steps {
                withCredentials([file(credentialsId: 'kubeconfig', variable: 'KUBECONFIG')]) {
                    sh '''
                        kubectl -n "$NAMESPACE" get pods -o wide
                        echo "API :"
                        kubectl get --raw "/api/v1/namespaces/$NAMESPACE/services/api:8000/proxy/api/health"
                        echo
                        echo "Dashboard :"
                        curl -fsS "$DASHBOARD_URL/_stcore/health"
                        echo
                        # Les pods tournent bien l'image de ce commit
                        kubectl -n "$NAMESPACE" get deployment api dashboard \
                            -o jsonpath='{range .items[*]}{.metadata.name}={.spec.template.spec.containers[0].image}{"\\n"}{end}' \
                            | tee /dev/stderr | grep -c ":$GIT_SHORT" | grep -qx 2
                    '''
                }
            }
        }
    }

    post {
        success {
            echo "Version ${env.GIT_SHORT} testée, analysée, publiée et déployée."
        }
        failure {
            echo "Pipeline en échec : voir l'étape en rouge. Rien n'est publié si les tests ou le Quality Gate échouent."
        }
    }
}

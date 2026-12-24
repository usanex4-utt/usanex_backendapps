
pipeline {
    agent any

    environment {
        // Python installation
        PYTHON_EXE = 'C:\\Users\\DELL\\AppData\\Local\\Programs\\Python\\Python312\\python.exe'

        // Render Deploy Hooks (Jenkins Secret Text credentials)
        RENDER_BACKEND_HOOK = credentials('render-deploy-hook')
        RENDER_NODE_HOOK = credentials('render-node-hook')
        RENDER_CPP_HOOK = credentials('render-cpp-hook')
    }

    options {
        timeout(time: 20, unit: 'MINUTES')
        buildDiscarder(logRotator(numToKeepStr: '5'))
        timestamps()
    }

    stages {

        // =====================================
        // 1. CHECKOUT BACKEND CODE
        // =====================================
        stage('1. Checkout Backend Code') {
            steps {
                echo 'Getting latest backend code from GitHub...'
                checkout scm
            }
        }

        // =====================================
        // 2. CHECK PYTHON & SETUP VENV
        // =====================================
        stage('2. Setup Python Environment') {
            steps {
                bat '''
                    @echo off

                    if not exist "%PYTHON_EXE%" (
                        echo ERROR: Python executable not found!
                        exit /b 1
                    )

                    "%PYTHON_EXE%" --version
                    if errorlevel 1 exit /b 1

                    "%PYTHON_EXE%" -m venv .venv
                    if errorlevel 1 exit /b 1

                    .venv\\Scripts\\python.exe -m pip install --upgrade pip
                    if errorlevel 1 exit /b 1

                    echo Python environment ready!
                '''
            }
        }

        // =====================================
        // 3. INSTALL BACKEND DEPENDENCIES
        // =====================================
        stage('3. Install Dependencies') {
            steps {
                bat '''
                    @echo off

                    if not exist requirements.txt (
                        echo ERROR: requirements.txt not found!
                        exit /b 1
                    )

                    .venv\\Scripts\\python.exe -m pip install -r requirements.txt
                    if errorlevel 1 exit /b 1

                    echo Dependencies installed!
                '''
            }
        }

        // =====================================
        // 4. BACKEND TEST
        // =====================================
        stage('4. Run Backend Tests') {
            steps {
                bat '''
                    @echo off

                    .venv\\Scripts\\python.exe -c "import backend.main; print('App imports successfully!')"

                    if errorlevel 1 exit /b 1

                    echo Backend test passed!
                '''
            }
        }

        // =====================================
        // 5. DEPLOY FASTAPI BACKEND
        // =====================================
        stage('5. Deploy Backend to Render') {
            steps {
                echo 'Triggering FastAPI Backend deployment...'

                bat '''
                    @echo off

                    curl.exe --fail --silent --show-error ^
                    --request POST "%RENDER_BACKEND_HOOK%"

                    if errorlevel 1 (
                        echo ERROR: Backend deployment trigger failed!
                        exit /b 1
                    )

                    echo Backend deployment triggered!
                '''
            }
        }

        // =====================================
        // 6. DEPLOY NODE CHAT SERVICE
        // =====================================
        stage('6. Deploy Node Chat to Render') {
            steps {
                echo 'Triggering Node Chat deployment...'

                bat '''
                    @echo off

                    curl.exe --fail --silent --show-error ^
                    --request POST "%RENDER_NODE_HOOK%"

                    if errorlevel 1 (
                        echo ERROR: Node deployment trigger failed!
                        exit /b 1
                    )

                    echo Node Chat deployment triggered!
                '''
            }
        }

        // =====================================
        // 7. DEPLOY C++ MEDIA WORKER
        // =====================================
        stage('7. Deploy C++ Worker to Render') {
            steps {
                echo 'Triggering C++ Media Worker deployment...'

                bat '''
                    @echo off

                    curl.exe --fail --silent --show-error ^
                    --request POST "%RENDER_CPP_HOOK%"

                    if errorlevel 1 (
                        echo ERROR: C++ deployment trigger failed!
                        exit /b 1
                    )

                    echo C++ Media Worker deployment triggered!
                '''
            }
        }
    }

    // =====================================
    // POST BUILD
    // =====================================
    post {

        success {
            echo '''
            =====================================
            ALL DEPLOYMENT REQUESTS TRIGGERED!

            1. FastAPI Backend
            2. Node Chat Service
            3. C++ Media Worker

            Backend tests passed.
            Render deployment requests accepted.
            =====================================
            '''
        }

        failure {
            echo '''
            =====================================
            PIPELINE FAILED!

            Check Jenkins Console Output.
            Check Render Deploy Events.

            =====================================
            '''
        }

        always {
            echo 'Jenkins pipeline execution completed.'
        }
    }
}
